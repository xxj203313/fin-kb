"""文档导入：校验、解析、切分、向量化、入库、删除。"""
import hashlib
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import chunker, config, db, llm, parsers, storage, vectorstore
from .schemas import DOC_TYPES, SUPPORTED_EXTENSIONS

logger = logging.getLogger("fin_kb.ingest")

SCAN_MIN_CHARS_PER_PAGE = 50


class IngestError(Exception):
    def __init__(self, message: str, code: str = "bad_request", status: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


def _sanitize_filename(name: str) -> str:
    name = Path(name).name
    name = re.sub(r'[\\/:*?"<>|]+', "_", name)
    return name[:120] or "file"


def validate_upload(filename: str, size: int, doc_type: str) -> str:
    """基础校验（同步，失败抛 IngestError）。返回规范化扩展名。"""
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise IngestError(
            f"不支持的文件格式 {ext or '(无扩展名)'}，支持的格式：PDF、DOCX、XLSX、CSV、MD、TXT、HTML",
            code="unsupported_format",
        )
    if doc_type not in DOC_TYPES:
        raise IngestError(
            f"请选择文档类型：{'/'.join(DOC_TYPES)}", code="invalid_doc_type"
        )
    if size > config.MAX_FILE_SIZE:
        raise IngestError(
            f"文件超过 {config.MAX_FILE_SIZE_MB}MB 上限", code="file_too_large"
        )
    if size == 0:
        raise IngestError("文件为空", code="empty_file")
    return ext


def save_upload(content: bytes, original_filename: str) -> Tuple[str, str, str]:
    """保存到 uploads 目录，返回 (stored_path, safe_name, sha256)。"""
    os.makedirs(config.UPLOAD_DIR, exist_ok=True)
    safe = _sanitize_filename(original_filename)
    sha = hashlib.sha256(content).hexdigest()
    stored = os.path.join(config.UPLOAD_DIR, f"{sha[:16]}_{safe}")
    if not os.path.exists(stored):
        with open(stored, "wb") as f:
            f.write(content)
    return stored, safe, sha


def _check_encrypted(path: str, ext: str) -> None:
    if ext != ".pdf":
        return
    import pymupdf as fitz

    try:
        doc = fitz.open(path)
    except Exception as e:  # noqa: BLE001
        raise IngestError(f"无法打开 PDF 文件：{e}", code="parse_error") from e
    try:
        if doc.needs_pass:
            raise IngestError("该 PDF 已加密，请去除密码后重新上传", code="encrypted")
    finally:
        doc.close()


def quick_inspect(path: str, ext: str) -> Dict[str, Any]:
    """上传时的快速质量检查（同步阶段）。返回 {"text_chars": int, "warning": str|None, "error": str|None}。

    - 空文本 → error（拒绝）
    - 疑似扫描件（每页文字极少）→ warning（可 force）
    """
    if ext == ".pdf":
        import pymupdf as fitz

        _check_encrypted(path, ext)
        try:
            doc = fitz.open(path)
        except Exception as e:  # noqa: BLE001
            raise IngestError(f"无法打开 PDF 文件：{e}", code="parse_error") from e
        try:
            pages = doc.page_count
            sample = min(pages, 10)
            chars = 0
            for i in range(sample):
                chars += len(doc[i].get_text().strip())
            avg = chars / max(sample, 1)
            if chars == 0:
                return {"text_chars": 0, "error": "无法从文档中提取任何文字（可能是图片或扫描件），请上传文字型文档", "warning": None}
            if avg < SCAN_MIN_CHARS_PER_PAGE:
                return {
                    "text_chars": chars,
                    "error": None,
                    "warning": f"疑似扫描件或图片型 PDF，提取到的文字很少（前 {sample} 页共 {chars} 字），检索效果可能很差。如确需导入请勾选“强制导入”。",
                }
            return {"text_chars": chars, "error": None, "warning": None}
        finally:
            doc.close()
    # 其他格式在后台解析时检查
    return {"text_chars": -1, "error": None, "warning": None}


def _fail_doc(doc_id: str, message: str) -> None:
    try:
        db.update_document(doc_id, {"status": "failed", "error": message})
    except Exception as e:  # noqa: BLE001
        logger.error("更新失败状态出错: %s", e)


def process_document(doc_id: str) -> None:
    """后台任务：解析 → 切分 → 向量化 → 入库。"""
    raw = db.get_document_raw(doc_id)
    if not raw:
        logger.warning("process_document: 文档 %s 不存在", doc_id)
        return
    path = raw.get("stored_path", "")
    ext = Path(path).suffix.lower()
    try:
        parsed = parsers.parse_file(path)
    except Exception as e:  # noqa: BLE001
        logger.exception("解析失败 %s", path)
        _fail_doc(doc_id, f"解析失败：{e}")
        return

    total_chars = parsed.get("quality", {}).get("total_chars", 0)
    if total_chars == 0 or not parsed.get("elements"):
        _fail_doc(doc_id, "无法从文档中提取任何文字（可能是图片或扫描件），请上传文字型文档")
        return

    # 标题/日期/发行方：用户填写的优先
    # 解析器兜底标题可能取自存储文件名（带 sha 前缀），此时改用原始文件名
    orig_stem = Path(raw.get("filename", "")).stem
    parsed_title = parsed.get("title") or ""
    if parsed_title and parsed_title == Path(path).stem and orig_stem:
        parsed_title = orig_stem
    title = raw.get("title") or parsed_title or orig_stem
    doc_date = raw.get("doc_date") or parsed.get("date", "")
    issuer = raw.get("issuer") or parsed.get("issuer", "")

    meta = {
        "doc_id": doc_id,
        "doc_type": raw.get("doc_type", ""),
        "title": title,
        "issuer": issuer,
        "doc_date": doc_date,
    }
    try:
        chunks = chunker.chunk_document(parsed, meta)
    except Exception as e:  # noqa: BLE001
        logger.exception("切分失败 %s", doc_id)
        _fail_doc(doc_id, f"切分失败：{e}")
        return
    if not chunks:
        _fail_doc(doc_id, "文档切分后没有可入库的内容")
        return

    # 图片块：上传内嵌图片到 MinIO，并把图片链接插入同页相邻的文本/表格块文本中
    image_urls_total = 0
    non_image = [c for c in chunks if c.get("kind") != "image"]
    image_chunks = [c for c in chunks if c.get("kind") == "image"]
    # 记录每个块在原始顺序中的位置，用于找同页最近的文本块
    order = {id(c): i for i, c in enumerate(chunks)}

    def nearest_host(img_chunk: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        page = img_chunk.get("page", 0)
        pos = order.get(id(img_chunk), 0)
        candidates = [c for c in non_image if c.get("page", 0) == page]
        if not candidates:
            return None
        before = [c for c in candidates if order.get(id(c), 0) < pos]
        if before:
            return max(before, key=lambda c: order.get(id(c), 0))
        after = [c for c in candidates if order.get(id(c), 0) > pos]
        if after:
            return min(after, key=lambda c: order.get(id(c), 0))
        return candidates[0]

    orphan_images: List[Dict[str, Any]] = []
    for ic in image_chunks:
        imgs = ic.pop("images", []) or []
        urls = storage.upload_images(imgs, title, page=ic.get("page", 0))
        if not urls:
            continue  # 未配置 MinIO 或上传失败：跳过该图片
        image_urls_total += len(urls)
        lines = []
        for i, url in enumerate(urls, start=1):
            label = f"图片{i}" if len(urls) > 1 else "图片"
            lines.append(f"![{label}]({url})")
            lines.append(f"图片链接：{url}")
        block = "\n".join(lines)
        host = nearest_host(ic)
        if host is not None:
            host["text"] = host["text"].rstrip() + "\n" + block
        else:
            ic["text"] = block
            ic["kind"] = "image"
            orphan_images.append(ic)

    # 保持原顺序：非图片块 + 无处挂靠的图片块（按原顺序）
    orphan_ids = {id(c) for c in orphan_images}
    chunks = [c for c in chunks if c.get("kind") != "image" or id(c) in orphan_ids]
    # 重新编号
    for i, c in enumerate(chunks):
        c["chunk_index"] = i
    if not chunks:
        _fail_doc(doc_id, "文档切分后没有可入库的内容")
        return

    try:
        texts = [
            (f"{c['title']} {c['section']}\n{c['text']}" if c["section"] else f"{c['title']}\n{c['text']}")
            for c in chunks
        ]
        vectors = llm.embed_texts(texts)
    except Exception as e:  # noqa: BLE001
        logger.exception("向量化失败 %s", doc_id)
        _fail_doc(doc_id, f"向量化失败：{e}")
        return

    try:
        # 幂等：先删旧块再插入
        vectorstore.delete_by_doc_id(doc_id)
        inserted = vectorstore.insert_chunks(chunks, vectors)
    except Exception as e:  # noqa: BLE001
        logger.exception("写入 Milvus 失败 %s", doc_id)
        _fail_doc(doc_id, f"写入向量库失败：{e}")
        return

    try:
        db.update_document(
            doc_id,
            {
                "status": "done",
                "chunk_count": inserted,
                "image_count": image_urls_total,
                "title": title,
                "doc_date": doc_date,
                "issuer": issuer,
                "error": None,
            },
        )
    except Exception as e:  # noqa: BLE001
        logger.error("更新文档状态失败: %s", e)
    logger.info("文档导入完成 %s：%s 块", doc_id, inserted)


def delete_document(doc_id: str) -> bool:
    """删除文档：向量、MongoDB 记录、原始文件。"""
    raw = db.get_document_raw(doc_id)
    if not raw:
        return False
    try:
        vectorstore.delete_by_doc_id(doc_id)
    except Exception as e:  # noqa: BLE001
        logger.warning("删除向量失败 %s: %s", doc_id, e)
        raise
    # 清理该文档上传到 MinIO 的图片（对象前缀为“文档标题/”）
    title = raw.get("title") or ""
    if title and storage.configured():
        try:
            storage.delete_prefix(storage.sanitize_folder(title) + "/")
        except Exception as e:  # noqa: BLE001
            logger.warning("清理 MinIO 图片失败 %s: %s", doc_id, e)
    stored = raw.get("stored_path", "")
    if stored and os.path.exists(stored):
        try:
            os.remove(stored)
        except OSError as e:
            logger.warning("删除原始文件失败 %s: %s", stored, e)
    return db.delete_document(doc_id)
