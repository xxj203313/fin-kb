"""切块器：解析元素 → 文本块列表。

规则（字数按字符数计，含标点）：
- 文本块上限 800 字：超过 800 字的按句末标点切分为不超过 800 字的片段（单句超长时硬切）。
- 文本块下限 200 字：小于 200 字的文本切片合并到相邻文本切片中（优先同章节，合并后不超过 800 字）。
- 表格块按 Markdown 表格单独成块；超过 60 行或 800 字按行拆分并重复表头（表格不参与文本合并）。
- 每个块携带元数据：doc_id/doc_type/title/issuer/doc_date/section/page/chunk_index/kind/text
"""
import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger("fin_kb.chunker")

MAX_CHUNK_CHARS = 800     # 文本块上限：大于该字数则切分
MIN_CHUNK_CHARS = 200     # 文本块下限：小于该字数则合并到相邻块
TABLE_MAX_ROWS = 60
TABLE_MAX_CHARS = MAX_CHUNK_CHARS

_SENT_SPLIT = re.compile(r"(?<=[。！？；!?;])")


def _split_long_text(text: str, max_len: int = MAX_CHUNK_CHARS) -> List[str]:
    """把超过 max_len 字的文本按句末标点拆成不超过 max_len 的片段。"""
    text = text.strip()
    if len(text) <= max_len:
        return [text] if text else []
    sentences = [s for s in _SENT_SPLIT.split(text) if s]
    pieces: List[str] = []
    cur = ""
    for s in sentences:
        while len(s) > max_len:
            # 单句超长：先尝试在逗号/顿号处断开，仍超长则硬切
            if cur:
                pieces.append(cur)
                cur = ""
            cut = max(s.rfind("，", 0, max_len), s.rfind("、", 0, max_len), s.rfind(",", 0, max_len))
            if cut >= max_len // 2:
                pieces.append(s[: cut + 1])
                s = s[cut + 1 :]
            else:
                pieces.append(s[:max_len])
                s = s[max_len:]
        if cur and len(cur) + len(s) > max_len:
            pieces.append(cur)
            cur = s
        else:
            cur += s
    if cur:
        pieces.append(cur)
    return [p.strip() for p in pieces if p.strip()]


def _split_table_md(md: str, max_rows: int = TABLE_MAX_ROWS, max_chars: int = TABLE_MAX_CHARS) -> List[str]:
    lines = md.split("\n")
    if len(lines) < 2:
        return [md] if md.strip() else []
    header = lines[:2]
    body = lines[2:]
    header_len = len("\n".join(header))
    if len(body) <= max_rows and len(md) <= max_chars:
        return [md]
    # 按行数或字符数拆分（每段重复表头）
    parts: List[str] = []
    cur: List[str] = []
    cur_len = header_len
    for row in body:
        row_len = len(row) + 1
        if cur and (len(cur) >= max_rows or cur_len + row_len > max_chars):
            parts.append("\n".join(header + cur))
            cur = []
            cur_len = header_len
        cur.append(row)
        cur_len += row_len
    if cur:
        parts.append("\n".join(header + cur))
    return parts


def _balanced_split(text: str, max_len: int = MAX_CHUNK_CHARS) -> List[str]:
    """把文本按句子边界尽量均分成若干段，每段不超过 max_len 字。"""
    text = text.strip()
    if len(text) <= max_len:
        return [text] if text else []
    n_parts = (len(text) + max_len - 1) // max_len
    target = len(text) // n_parts
    sentences = [s for s in _SENT_SPLIT.split(text) if s]
    if len(sentences) <= 1:
        # 无句末标点（如长表格行/无标点文本）：按字数均分硬切
        size = (len(text) + n_parts - 1) // n_parts
        return [text[i : i + size] for i in range(0, len(text), size) if text[i : i + size].strip()]
    parts: List[str] = []
    cur = ""
    remaining_parts = n_parts
    for s in sentences:
        remaining_len = len(text) - sum(len(p) for p in parts)
        need = remaining_parts - 1
        if cur and (len(cur) + len(s) > max_len or (need > 0 and len(cur) >= target and len(cur) + len(s) > target)):
            parts.append(cur)
            remaining_parts -= 1
            cur = s
        else:
            cur += s
    if cur:
        parts.append(cur)
    # 兜底：仍有超长段则递归按 max_len 切
    out: List[str] = []
    for p in parts:
        if len(p) > max_len:
            out.extend(_split_long_text(p, max_len))
        elif p.strip():
            out.append(p.strip())
    return out


def _merge_small_text_chunks(chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把小于 MIN_CHUNK_CHARS 字的文本块合并到相邻块，保证合并后不超过 MAX_CHUNK_CHARS 字。

    合并对象优先级（先找“轻”的合并方式）：
    1. 相邻（前/后）同章节的文本块，直接合并；
    2. 相邻（前/后）任意文本块，直接合并；
    3. 相邻文本块直接合并会超过 800 字时：把两者文本合并后按句子边界重新均分（如 700+150=850 → 425+425），
       既保证 ≤800 字，也消除 <200 字的碎片；
    4. 相邻是表格块（无文本块可合并时），合并到表格块之后/之前（合并后仍不超过 800 字）。
    图片块不参与合并。
    """
    def text_fit(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
        return (
            a["kind"] == "text"
            and b["kind"] == "text"
            and len(a["text"]) + len(b["text"]) + 1 <= MAX_CHUNK_CHARS
        )

    def table_fit(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
        other = b if a["kind"] == "table" else a
        return (
            (a["kind"] == "table" or b["kind"] == "table")
            and other["kind"] == "text"
            and len(a["text"]) + len(b["text"]) + 1 <= MAX_CHUNK_CHARS
        )

    def merge_into(target: Dict[str, Any], small: Dict[str, Any], small_first: bool) -> None:
        if small_first:
            target["text"] = small["text"] + "\n" + target["text"]
        else:
            target["text"] = target["text"] + "\n" + small["text"]

    def try_redistribute(i: int) -> bool:
        """把 chunks[i]（小文本块）与相邻文本块合并后重新均分。成功返回 True。"""
        ch = chunks[i]
        for j, small_first in ((i - 1, False), (i + 1, True)):
            if j < 0 or j >= len(chunks):
                continue
            nb = chunks[j]
            if nb["kind"] != "text":
                continue
            combined = (ch["text"] + "\n" + nb["text"]) if small_first else (nb["text"] + "\n" + ch["text"])
            parts = _balanced_split(combined, MAX_CHUNK_CHARS)
            # 重新均分后不应再出现 <200 字的碎片（至少 2 段时每段需 >=200）
            if len(parts) >= 2 and all(len(p) >= MIN_CHUNK_CHARS for p in parts):
                lo, hi = min(i, j), max(i, j)
                section = nb["section"]
                page = nb["page"]
                new_chunks = [
                    {
                        "doc_id": nb["doc_id"],
                        "doc_type": nb["doc_type"],
                        "title": nb["title"],
                        "issuer": nb["issuer"],
                        "doc_date": nb["doc_date"],
                        "section": section,
                        "page": page,
                        "kind": "text",
                        "text": p,
                    }
                    for p in parts
                ]
                chunks[lo : hi + 1] = new_chunks
                return True
        return False

    changed = True
    while changed:
        changed = False
        i = 0
        while i < len(chunks):
            ch = chunks[i]
            if ch["kind"] != "text" or len(ch["text"]) >= MIN_CHUNK_CHARS:
                i += 1
                continue
            prev_ch = chunks[i - 1] if i > 0 else None
            next_ch = chunks[i + 1] if i + 1 < len(chunks) else None
            # 1. 同章节文本块直接合并
            if prev_ch is not None and text_fit(prev_ch, ch) and prev_ch["section"] == ch["section"]:
                merge_into(prev_ch, ch, small_first=False); chunks.pop(i); changed = True; continue
            if next_ch is not None and text_fit(ch, next_ch) and next_ch["section"] == ch["section"]:
                merge_into(next_ch, ch, small_first=True); chunks.pop(i); changed = True; continue
            # 2. 任意相邻文本块直接合并
            if prev_ch is not None and text_fit(prev_ch, ch):
                merge_into(prev_ch, ch, small_first=False); chunks.pop(i); changed = True; continue
            if next_ch is not None and text_fit(ch, next_ch):
                merge_into(next_ch, ch, small_first=True); chunks.pop(i); changed = True; continue
            # 3. 合并超上限：与相邻文本块合并后重新均分
            if try_redistribute(i):
                changed = True
                continue
            # 4. 相邻表格块（合并后仍不超过上限）
            if prev_ch is not None and table_fit(prev_ch, ch):
                merge_into(prev_ch, ch, small_first=False); chunks.pop(i); changed = True; continue
            if next_ch is not None and table_fit(ch, next_ch):
                merge_into(next_ch, ch, small_first=True); chunks.pop(i); changed = True; continue
            i += 1
    return chunks


def chunk_document(
    parsed: Dict[str, Any],
    meta: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """parsed: parse_file 的输出；meta: doc_id/doc_type/title/issuer/doc_date。"""
    elements = parsed.get("elements", [])
    chunks: List[Dict[str, Any]] = []

    def emit(kind: str, text: str, section: str, page: int) -> None:
        text = text.strip()
        if not text:
            return
        chunks.append(
            {
                "doc_id": meta["doc_id"],
                "doc_type": meta.get("doc_type", ""),
                "title": meta.get("title", ""),
                "issuer": meta.get("issuer", ""),
                "doc_date": meta.get("doc_date", ""),
                "section": section or "",
                "page": int(page or 0),
                "kind": kind,
                "text": text,
            }
        )

    # 文本元素先按 (section, page) 连续聚合，累计到接近 800 字或切换章节/页时输出
    buf_text: List[str] = []
    buf_section = ""
    buf_page = 0

    def flush_buf() -> None:
        nonlocal buf_text, buf_section, buf_page
        if not buf_text:
            return
        combined = "\n".join(buf_text).strip()
        buf_text = []
        if not combined:
            return
        for piece in _split_long_text(combined, MAX_CHUNK_CHARS):
            emit("text", piece, buf_section, buf_page)

    for el in elements:
        kind = el.get("kind", "text")
        text = (el.get("text") or "").strip()
        section = el.get("section", "") or ""
        page = int(el.get("page", 0) or 0)
        images = el.get("images") or []
        if images:
            flush_buf()
        if kind == "image":
            # 图片元素：生成图片块（无文字），由 ingest 上传到 MinIO 后回填 text 为 Markdown 图片链接
            if images:
                emit("image", "__IMAGE_PLACEHOLDER__", section, page)
                chunks[-1]["images"] = images
            continue
        if not text:
            continue
        if kind == "table":
            flush_buf()
            for part in _split_table_md(text):
                emit("table", part, section, page)
        else:
            # 文本元素：同一 section 且累计不超 800 字则合并，否则先输出已有缓冲
            cur_len = sum(len(t) for t in buf_text) + max(len(buf_text) - 1, 0)
            if buf_text and (section != buf_section or page != buf_page or cur_len + 1 + len(text) > MAX_CHUNK_CHARS):
                flush_buf()
            if not buf_text:
                buf_section, buf_page = section, page
            buf_text.append(text)
            if sum(len(t) for t in buf_text) + len(buf_text) - 1 >= MAX_CHUNK_CHARS:
                flush_buf()
        # 附带在文本/表格元素上的图片：作为独立图片块紧随其后
        if images:
            flush_buf()
            emit("image", "__IMAGE_PLACEHOLDER__", section, page)
            chunks[-1]["images"] = images
    flush_buf()

    # 把小于 200 字的文本切片合并到相邻文本切片（合并后不超过 800 字）
    merged = _merge_small_text_chunks(chunks)

    # 过滤空块并编号
    out: List[Dict[str, Any]] = []
    for ch in merged:
        if not ch["text"].strip():
            continue
        ch["chunk_index"] = len(out)
        out.append(ch)
    return out
