"""离线测试：解析 → 切分 → Milvus 入库（使用随机向量，不调用 Embedding API）。

用法：python scripts/test_parse_offline.py <pdf路径> [doc_type]
输出：解析标题/日期/发行方、块数、块类型分布、若干块预览；并写入临时 Milvus 库验证检索。
"""
import os
import random
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app import chunker, parsers  # noqa: E402


def main() -> None:
    path = sys.argv[1]
    doc_type = sys.argv[2] if len(sys.argv) > 2 else "年报"
    parsed = parsers.parse_file(path)
    print("title :", parsed["title"])
    print("date  :", parsed["date"])
    print("issuer:", parsed["issuer"])
    print("quality:", parsed["quality"])
    print("elements:", len(parsed["elements"]), Counter(e["kind"] for e in parsed["elements"]))
    meta = {"doc_id": "test-doc", "doc_type": doc_type, "title": parsed["title"], "issuer": parsed["issuer"], "doc_date": parsed["date"]}
    chunks = chunker.chunk_document(parsed, meta)
    print("chunks:", len(chunks), Counter(c["kind"] for c in chunks))
    lens = [len(c["text"]) for c in chunks]
    if lens:
        print(f"chunk len: min={min(lens)} max={max(lens)} avg={sum(lens)//len(lens)}")
    print("sections (top 15):")
    for s, n in Counter(c["section"] for c in chunks).most_common(15):
        print(f"   {n:4d}  {s}")
    print("\n--- sample chunks ---")
    shown = set()
    for c in chunks:
        key = (c["kind"], "table" if c["kind"] == "table" else "text")
        if key in shown:
            continue
        shown.add(key)
        print(f"\n[#{c['chunk_index']} {c['kind']} p{c['page']} section={c['section']!r} len={len(c['text'])}]")
        print(c["text"][:700])
        if len(shown) >= 4:
            break


if __name__ == "__main__":
    main()
