"""命令行导入：python scripts/import_cli.py <文件或目录> --type 年报 [--title ...] [--date ...] [--issuer ...] [--force]

复用后端 ingest 逻辑：校验 → 快速检查 → 入库 → 同步处理（不依赖 HTTP 服务）。
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app import config, db, ingest, vectorstore  # noqa: E402
from backend.app.schemas import DOC_TYPES, SUPPORTED_EXTENSIONS  # noqa: E402


def import_one(path: str, args) -> bool:
    p = Path(path)
    if not p.is_file():
        print(f"[跳过] 不是文件：{path}")
        return False
    content = p.read_bytes()
    try:
        ext = ingest.validate_upload(p.name, len(content), args.type)
    except ingest.IngestError as e:
        print(f"[失败] {p.name}：{e.message}")
        return False

    stored_path, safe_name, sha = ingest.save_upload(content, p.name)
    try:
        inspect = ingest.quick_inspect(stored_path, ext)
    except ingest.IngestError as e:
        print(f"[失败] {p.name}：{e.message}")
        return False

    if inspect.get("error"):
        print(f"[失败] {p.name}：{inspect['error']}")
        return False
    warnings = []
    if inspect.get("warning"):
        if not args.force:
            print(f"[跳过] {p.name}：{inspect['warning']}（加 --force 强制导入）")
            return False
        warnings.append("疑似扫描件，已强制导入")
        print(f"[警告] {p.name}：{inspect['warning']}")

    dup = db.find_document_by_sha(sha)
    if dup and not args.force:
        print(f"[跳过] {p.name}：已存在相同内容的文档《{dup.get('title') or dup.get('filename')}》（加 --force 仍要导入）")
        return False

    doc_id = db.create_document(
        {
            "title": args.title or "",
            "doc_type": args.type,
            "issuer": args.issuer or "",
            "doc_date": args.date or "",
            "filename": safe_name,
            "stored_path": stored_path,
            "size": len(content),
            "sha256": sha,
            "warnings": warnings,
        }
    )
    print(f"[处理中] {p.name} -> doc_id={doc_id}")
    ingest.process_document(doc_id)
    doc = db.get_document(doc_id)
    if doc and doc.get("status") == "done":
        print(
            f"[成功] 《{doc.get('title')}》 类型={doc.get('doc_type')} 日期={doc.get('doc_date')} "
            f"发行方={doc.get('issuer')} 块数={doc.get('chunk_count')}"
        )
        return True
    print(f"[失败] {p.name}：{doc.get('error') if doc else '未知错误'}")
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="导入金融文档到知识库")
    parser.add_argument("paths", nargs="+", help="文件或目录路径")
    parser.add_argument("--type", required=True, choices=DOC_TYPES, help="文档类型")
    parser.add_argument("--title", default="", help="文档标题（默认自动提取）")
    parser.add_argument("--date", default="", help="文档日期 YYYY-MM-DD（默认自动提取）")
    parser.add_argument("--issuer", default="", help="发行方（默认自动提取）")
    parser.add_argument("--force", action="store_true", help="忽略警告/重复继续导入")
    args = parser.parse_args()

    if not db.ping():
        print("错误：MongoDB 不可用，请先启动 Docker Desktop 并执行 docker compose up -d")
        return 1
    db.init_indexes()
    vectorstore.get_client()

    files = []
    for raw in args.paths:
        p = Path(raw)
        if p.is_dir():
            files.extend(sorted(str(x) for x in p.iterdir() if x.is_file() and x.suffix.lower() in SUPPORTED_EXTENSIONS))
        else:
            files.append(str(p))
    if not files:
        print("没有找到可导入的文件")
        return 1

    ok = 0
    for f in files:
        if import_one(f, args):
            ok += 1
    print(f"\n完成：成功 {ok} / {len(files)}")
    return 0 if ok == len(files) else 1


if __name__ == "__main__":
    raise SystemExit(main())
