"""Milvus 向量库访问层：建表、插入、删除、混合检索。

连接方式由 .env 决定：
- MILVUS_URL 非空 → 连接远程 Milvus（如 http://192.168.10.170:19530）
- MILVUS_URL 为空 → 使用本地 Milvus Lite 文件库（data/milvus/fin_kb.db）
"""
import hashlib
import logging
import os
from typing import Any, Dict, List, Optional

from pymilvus import (
    AnnSearchRequest,
    DataType,
    Function,
    FunctionType,
    MilvusClient,
    RRFRanker,
)

from . import config

logger = logging.getLogger("fin_kb.vectorstore")

COLLECTION = "fin_kb_chunks"

_client: Optional[MilvusClient] = None


def is_remote() -> bool:
    return bool(config.MILVUS_URL)


def _ensure_dir() -> None:
    if not is_remote():
        os.makedirs(os.path.dirname(config.MILVUS_DB_PATH), exist_ok=True)


def make_chunk_id(doc_id: str, chunk_index: int) -> int:
    digest = hashlib.sha256(f"{doc_id}:{chunk_index}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def get_client() -> MilvusClient:
    global _client
    if _client is None:
        _ensure_dir()
        if is_remote():
            kwargs = {"uri": config.MILVUS_URL}
            if config.MILVUS_TOKEN:
                kwargs["token"] = config.MILVUS_TOKEN
            _client = MilvusClient(**kwargs)
        else:
            _client = MilvusClient(config.MILVUS_DB_PATH)
        _ensure_collection(_client)
    return _client


def _ensure_collection(client: MilvusClient) -> None:
    if client.has_collection(COLLECTION):
        try:
            client.load_collection(COLLECTION)
        except Exception as e:  # noqa: BLE001
            logger.debug("load_collection: %s", e)
        return
    logger.info("创建 Milvus 集合 %s（分析器=%s，远程=%s）", COLLECTION, config.MILVUS_ANALYZER, is_remote())
    schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
    schema.add_field("id", DataType.INT64, is_primary=True)
    schema.add_field("doc_id", DataType.VARCHAR, max_length=64)
    schema.add_field("doc_type", DataType.VARCHAR, max_length=32)
    schema.add_field("title", DataType.VARCHAR, max_length=512)
    schema.add_field("issuer", DataType.VARCHAR, max_length=256)
    schema.add_field("doc_date", DataType.VARCHAR, max_length=32)
    schema.add_field("section", DataType.VARCHAR, max_length=1024)
    schema.add_field("page", DataType.INT64)
    schema.add_field("chunk_index", DataType.INT64)
    schema.add_field("kind", DataType.VARCHAR, max_length=16)
    schema.add_field(
        "text",
        DataType.VARCHAR,
        max_length=65535,
        enable_analyzer=True,
        analyzer_params={"type": config.MILVUS_ANALYZER},
    )
    schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)
    schema.add_field("dense", DataType.FLOAT_VECTOR, dim=config.EMBEDDING_DIM)

    bm25 = Function(
        name="text_bm25_emb",
        function_type=FunctionType.BM25,
        input_field_names=["text"],
        output_field_names=["sparse"],
    )
    schema.add_function(bm25)

    index_params = client.prepare_index_params()
    index_params.add_index(field_name="dense", index_type="AUTOINDEX", metric_type="COSINE")
    index_params.add_index(
        field_name="sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="BM25"
    )
    client.create_collection(COLLECTION, schema=schema, index_params=index_params)
    try:
        client.load_collection(COLLECTION)
    except Exception as e:  # noqa: BLE001
        logger.debug("load_collection after create: %s", e)


def is_ready() -> bool:
    try:
        return get_client().has_collection(COLLECTION)
    except Exception as e:  # noqa: BLE001
        logger.warning("Milvus 不可用: %s", e)
        return False


def insert_chunks(chunks: List[Dict[str, Any]], dense_vectors: List[List[float]]) -> int:
    """插入块。每个 chunk 需含 doc_id/doc_type/title/issuer/doc_date/section/page/chunk_index/kind/text。"""
    if not chunks:
        return 0
    rows = []
    for ch, vec in zip(chunks, dense_vectors):
        rows.append(
            {
                "id": make_chunk_id(ch["doc_id"], ch["chunk_index"]),
                "doc_id": ch["doc_id"],
                "doc_type": ch.get("doc_type", ""),
                "title": ch.get("title", "")[:512],
                "issuer": ch.get("issuer", "")[:256],
                "doc_date": ch.get("doc_date", "")[:32],
                "section": ch.get("section", "")[:1024],
                "page": int(ch.get("page", 0) or 0),
                "chunk_index": int(ch.get("chunk_index", 0) or 0),
                "kind": ch.get("kind", "text"),
                "text": ch.get("text", "")[:65000],
                "dense": vec,
            }
        )
    client = get_client()
    batch = 50
    for i in range(0, len(rows), batch):
        client.insert(COLLECTION, rows[i : i + batch])
    client.flush(COLLECTION)
    return len(rows)


def delete_by_doc_id(doc_id: str) -> None:
    client = get_client()
    escaped = doc_id.replace('"', '\\"')
    client.delete(COLLECTION, filter=f'doc_id == "{escaped}"')
    client.flush(COLLECTION)


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_filter(
    doc_types: Optional[List[str]] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    issuer: Optional[str] = None,
) -> str:
    parts: List[str] = []
    if doc_types:
        values = ", ".join(f'"{_escape(t)}"' for t in doc_types if t)
        if values:
            parts.append(f"doc_type in [{values}]")
    if date_from:
        parts.append(f'doc_date >= "{_escape(date_from)}"')
    if date_to:
        parts.append(f'doc_date <= "{_escape(date_to)}"')
    if issuer:
        parts.append(f'issuer like "%{_escape(issuer)}%"')
    return " and ".join(parts)


def hybrid_search(
    query_text: str,
    query_vector: List[float],
    top_k: int = 20,
    filter_expr: str = "",
    output_fields: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """稠密 + BM25 稀疏 → RRF 融合。返回按融合得分降序的块列表。"""
    client = get_client()
    fields = output_fields or [
        "doc_id",
        "doc_type",
        "title",
        "issuer",
        "doc_date",
        "section",
        "page",
        "chunk_index",
        "kind",
        "text",
    ]
    expr = filter_expr or None
    dense_req = AnnSearchRequest(
        data=[query_vector],
        anns_field="dense",
        param={"metric_type": "COSINE"},
        limit=top_k,
        expr=expr,
    )
    sparse_req = AnnSearchRequest(
        data=[query_text],
        anns_field="sparse",
        param={"metric_type": "BM25"},
        limit=top_k,
        expr=expr,
    )
    res = client.hybrid_search(
        COLLECTION,
        [dense_req, sparse_req],
        ranker=RRFRanker(),
        limit=top_k,
        output_fields=fields,
    )
    hits = res[0] if res else []
    out: List[Dict[str, Any]] = []
    for h in hits:
        entity = h.get("entity", {})
        item = {f: entity.get(f) for f in fields}
        item["id"] = h.get("id")
        item["rrf_score"] = h.get("distance", 0.0)
        out.append(item)
    return out


def dense_search(
    query_vector: List[float],
    top_k: int = 10,
    filter_expr: str = "",
    output_fields: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """纯稠密向量检索（HyDE 假设性文档检索使用：假设性答案与文档同分布，只走语义向量）。"""
    client = get_client()
    fields = output_fields or [
        "doc_id",
        "doc_type",
        "title",
        "issuer",
        "doc_date",
        "section",
        "page",
        "chunk_index",
        "kind",
        "text",
    ]
    try:
        res = client.search(
            COLLECTION,
            data=[query_vector],
            anns_field="dense",
            search_params={"metric_type": "COSINE"},
            limit=top_k,
            filter=filter_expr or "",
            output_fields=fields,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("dense_search 失败: %s", e)
        return []
    hits = res[0] if res else []
    out: List[Dict[str, Any]] = []
    for h in hits:
        entity = h.get("entity", {})
        item = {f: entity.get(f) for f in fields}
        item["id"] = h.get("id")
        item["dense_score"] = h.get("distance", 0.0)
        out.append(item)
    return out


def query_by_doc_page(doc_id: str, page: int, chunk_index: int, delta: int = 1) -> List[Dict[str, Any]]:
    """查询同文档同页、chunk_index 相邻的块（表格续块/相邻图片块）。"""
    client = get_client()
    escaped = _escape(doc_id)
    try:
        rows = client.query(
            COLLECTION,
            filter=f'doc_id == "{escaped}" and page == {page} and chunk_index in [{chunk_index - delta}, {chunk_index + delta}]',
            output_fields=[
                "doc_id", "doc_type", "title", "issuer", "doc_date",
                "section", "page", "chunk_index", "kind", "text",
            ],
            limit=4,
        )
        return rows
    except Exception as e:  # noqa: BLE001
        logger.debug("query_by_doc_page: %s", e)
        return []


def list_chunks_by_doc(doc_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    client = get_client()
    escaped = _escape(doc_id)
    rows = client.query(
        COLLECTION,
        filter=f'doc_id == "{escaped}"',
        output_fields=[
            "doc_id",
            "chunk_index",
            "kind",
            "section",
            "page",
            "text",
        ],
        limit=limit,
    )
    rows.sort(key=lambda r: r.get("chunk_index", 0))
    return rows


def count_chunks(doc_id: str) -> int:
    try:
        client = get_client()
        escaped = _escape(doc_id)
        res = client.query(
            COLLECTION,
            filter=f'doc_id == "{escaped}"',
            output_fields=["count(*)"],
        )
        return int(res[0].get("count(*)", 0)) if res else 0
    except Exception:  # noqa: BLE001
        return 0
