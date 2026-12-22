"""查看 Milvus 向量库中的数据。

连接方式由 .env 的 MILVUS_URL 决定：
- 非空 → 远程 Milvus（如 http://192.168.10.170:19530），可随时运行，无需停止后端；
- 为空 → 本地 Milvus Lite 文件库（data/milvus/fin_kb.db），单进程独占，运行前需先停止后端服务。

用法：
  python scripts/milvus_inspect.py                          # 概览：集合、字段、总条数、按类型统计
  python scripts/milvus_inspect.py --docs                   # 按文档分组统计（doc_id/标题/块数）
  python scripts/milvus_inspect.py --doc <doc_id或标题关键字>  # 查看某文档的块（默认前 10 条）
  python scripts/milvus_inspect.py --keyword "营业收入"       # BM25 关键词检索（不需要 Embedding API）
  python scripts/milvus_inspect.py --search "公司营业收入" --topk 5   # 混合检索 + 重排（需要 Embedding/Rerank 配置）
  python scripts/milvus_inspect.py --chunk <id>              # 查看指定主键的完整内容
  python scripts/milvus_inspect.py --full                   # 显示块完整文本（默认截断 200 字）
"""
import argparse
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app import config, vectorstore  # noqa: E402

OUTPUT_FIELDS = [
    "doc_id", "doc_type", "title", "issuer", "doc_date",
    "section", "page", "chunk_index", "kind", "text",
]


def _clip(text: str, n: int = 200) -> str:
    text = (text or "").replace("\n", " ⏎ ")
    return text if len(text) <= n else text[:n] + "…"


def cmd_overview(client, args) -> None:
    if vectorstore.is_remote():
        print(f"连接地址  ：{config.MILVUS_URL}（远程 Milvus）")
    else:
        print(f"数据库文件：{config.MILVUS_DB_PATH}（本地 Milvus Lite）")
    print(f"集合列表  ：{client.list_collections()}")
    if not client.has_collection(vectorstore.COLLECTION):
        print("集合不存在（尚未导入过文档）")
        return
    stats = client.get_collection_stats(vectorstore.COLLECTION)
    print(f"总条数    ：{stats.get('row_count')}")

    desc = client.describe_collection(vectorstore.COLLECTION)
    print("\n字段（schema）：")
    for f in desc.get("fields", []):
        extra = ""
        if f.get("type") == 101:  # FLOAT_VECTOR
            extra = f" dim={f.get('params', {}).get('dim')}"
        if f.get("type") == 104:  # VARCHAR
            extra = f" max_length={f.get('params', {}).get('max_length')}"
        print(f"  - {f.get('name'):<12} type={f.get('type')}{extra}")
    funcs = desc.get("functions") or []
    if funcs:
        print("函数（BM25 全文向量自动生成）：")
        for fn in funcs:
            print(f"  - {fn}")

    print("\n按文档类型统计：")
    rows = client.query(vectorstore.COLLECTION, filter="", output_fields=["doc_type"], limit=16384)
    cnt = Counter(r.get("doc_type") for r in rows)
    kind = Counter(r.get("kind") for r in client.query(vectorstore.COLLECTION, filter="", output_fields=["kind"], limit=16384))
    for k, v in cnt.most_common():
        print(f"  {k}: {v} 块")
    print("按块类型统计：", dict(kind))


def cmd_docs(client, args) -> None:
    rows = client.query(
        vectorstore.COLLECTION,
        filter="",
        output_fields=["doc_id", "doc_type", "title", "chunk_count_unused" if False else "chunk_index", "kind"],
        limit=16384,
    )
    groups = {}
    for r in rows:
        g = groups.setdefault(r.get("doc_id"), {"title": r.get("title"), "doc_type": r.get("doc_type"), "n": 0, "kinds": Counter()})
        g["n"] += 1
        g["kinds"][r.get("kind")] += 1
    print(f"共 {len(groups)} 个文档：")
    for doc_id, g in groups.items():
        print(f"  {doc_id} | {g['doc_type']} | {g['title']} | {g['n']} 块 {dict(g['kinds'])}")


def _print_chunks(rows, full: bool) -> None:
    for r in rows:
        print("-" * 80)
        print(f"id={r.get('id')} chunk_index={r.get('chunk_index')} kind={r.get('kind')} page={r.get('page')} "
              f"doc_type={r.get('doc_type')} title={r.get('title')}")
        print(f"section: {r.get('section')}")
        print("text   :", (r.get("text") or "") if full else _clip(r.get("text") or "", 200))


def cmd_doc(client, args) -> None:
    key = args.doc
    # 先按 doc_id 精确匹配，否则按标题模糊匹配
    rows = client.query(vectorstore.COLLECTION, filter=f'doc_id == "{key}"', output_fields=OUTPUT_FIELDS + ["id"], limit=16384)
    if not rows:
        all_rows = client.query(vectorstore.COLLECTION, filter="", output_fields=["doc_id", "title", "doc_type"], limit=16384)
        matched = {r["doc_id"] for r in all_rows if key in (r.get("title") or "")}
        if not matched:
            print(f"未找到匹配“{key}”的文档")
            return
        print(f"匹配到 {len(matched)} 个文档：{matched}")
        rows = []
        for did in matched:
            rows += client.query(vectorstore.COLLECTION, filter=f'doc_id == "{did}"', output_fields=OUTPUT_FIELDS + ["id"], limit=16384)
    rows.sort(key=lambda r: (r.get("doc_id", ""), r.get("chunk_index", 0)))
    print(f"共 {len(rows)} 块，显示前 {min(len(rows), args.limit)} 块：")
    _print_chunks(rows[: args.limit], args.full)


def cmd_chunk(client, args) -> None:
    rows = client.query(vectorstore.COLLECTION, ids=[int(args.chunk)], output_fields=OUTPUT_FIELDS + ["id"])
    if not rows:
        print("未找到该主键")
        return
    _print_chunks(rows, True)


def cmd_keyword(client, args) -> None:
    """BM25 关键词检索（不需要调用 Embedding API）。"""
    res = client.search(
        vectorstore.COLLECTION,
        data=[args.keyword],
        anns_field="sparse",
        limit=args.topk,
        output_fields=OUTPUT_FIELDS,
    )
    hits = res[0] if res else []
    print(f"BM25 关键词检索“{args.keyword}”命中 {len(hits)} 条：")
    for h in hits:
        e = h.get("entity", {})
        print("-" * 80)
        print(f"score={h.get('distance'):.4f} page={e.get('page')} kind={e.get('kind')} section={e.get('section')}")
        print("text:", (e.get("text") or "") if args.full else _clip(e.get("text") or "", 200))


def cmd_search(client, args) -> None:
    """混合检索（稠密 + BM25 + RRF）+ Rerank，走与问答相同的检索管线。"""
    from backend.app import rag

    chunks = rag.retrieve(args.search, top_k=args.topk * 3)
    print(f"混合检索“{args.search}”返回 {len(chunks)} 条：")
    for i, c in enumerate(chunks[: args.topk], start=1):
        score = c.get("relevance_score")
        print("-" * 80)
        print(f"[{i}] rerank_score={score if score is not None else 'N/A'} rrf={c.get('rrf_score', 0):.4f} "
              f"page={c.get('page')} kind={c.get('kind')} section={c.get('section')}")
        print("text:", (c.get("text") or "") if args.full else _clip(c.get("text") or "", 200))


def main() -> int:
    parser = argparse.ArgumentParser(description="查看 Milvus Lite 向量库数据")
    parser.add_argument("--docs", action="store_true", help="按文档分组统计")
    parser.add_argument("--doc", default="", help="查看某文档的块（doc_id 或标题关键字）")
    parser.add_argument("--chunk", default="", help="按主键查看单个块")
    parser.add_argument("--keyword", default="", help="BM25 关键词检索")
    parser.add_argument("--search", default="", help="混合检索 + 重排")
    parser.add_argument("--topk", type=int, default=5)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--full", action="store_true", help="显示完整文本")
    args = parser.parse_args()

    try:
        client = vectorstore.get_client()
    except Exception as e:  # noqa: BLE001
        print("打开 Milvus 失败：", e)
        if not vectorstore.is_remote():
            print("提示：本地 Milvus Lite 单进程独占数据库文件，请先停止后端服务（uvicorn）后再运行本脚本；")
        print("      或在 .env 中配置 MILVUS_URL 连接远程 Milvus。")
        return 1

    if args.docs:
        cmd_docs(client, args)
    elif args.doc:
        cmd_doc(client, args)
    elif args.chunk:
        cmd_chunk(client, args)
    elif args.keyword:
        cmd_keyword(client, args)
    elif args.search:
        cmd_search(client, args)
    else:
        cmd_overview(client, args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
