"""MongoDB 访问层：会话与文档元数据。"""
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import MongoClient
from pymongo.collection import Collection
from pymongo.errors import PyMongoError

from . import config

logger = logging.getLogger("fin_kb.db")

_client: Optional[MongoClient] = None
_available: Optional[bool] = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _to_oid(value: str) -> Optional[ObjectId]:
    try:
        return ObjectId(value)
    except (InvalidId, TypeError):
        return None


def get_client() -> MongoClient:
    global _client
    if _client is None:
        _client = MongoClient(
            config.MONGO_URI,
            serverSelectionTimeoutMS=3000,
            connectTimeoutMS=3000,
        )
    return _client


def db():
    return get_client()[config.MONGO_DB]


def conversations() -> Collection:
    return db()["conversations"]


def documents() -> Collection:
    return db()["documents"]


def users() -> Collection:
    return db()["users"]


def sessions() -> Collection:
    return db()["sessions"]


def ping() -> bool:
    global _available
    try:
        get_client().admin.command("ping")
        _available = True
    except Exception as e:  # noqa: BLE001
        logger.warning("MongoDB 不可用: %s", e)
        _available = False
    return bool(_available)


def is_available() -> bool:
    if _available is None:
        return ping()
    return _available


def init_indexes() -> None:
    try:
        conversations().create_index([("user_id", 1), ("updated_at", -1)])
        conversations().create_index([("created_at", -1)])
        documents().create_index([("created_at", -1)])
        documents().create_index([("sha256", 1)])
        users().create_index([("username", 1)], unique=True)
        sessions().create_index([("token", 1)], unique=True)
        sessions().create_index([("expires_at", 1)], expireAfterSeconds=0)
    except PyMongoError as e:  # noqa: BLE001
        logger.warning("创建 MongoDB 索引失败: %s", e)


def _ser_conversation(doc: Dict[str, Any], with_messages: bool = True) -> Dict[str, Any]:
    out = {
        "id": str(doc["_id"]),
        "title": doc.get("title", ""),
        "created_at": doc.get("created_at", ""),
        "updated_at": doc.get("updated_at", ""),
        "message_count": len(doc.get("messages", [])),
    }
    if with_messages:
        out["messages"] = doc.get("messages", [])
    return out


def _ser_document(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": str(doc["_id"]),
        "title": doc.get("title", ""),
        "doc_type": doc.get("doc_type", ""),
        "issuer": doc.get("issuer", ""),
        "doc_date": doc.get("doc_date", ""),
        "filename": doc.get("filename", ""),
        "size": doc.get("size", 0),
        "status": doc.get("status", ""),
        "error": doc.get("error"),
        "chunk_count": doc.get("chunk_count", 0),
        "image_count": doc.get("image_count", 0),
        "warnings": doc.get("warnings", []),
        "created_at": doc.get("created_at", ""),
        "updated_at": doc.get("updated_at", ""),
    }


# ---------------- 会话（按 user_id 隔离） ----------------

def create_conversation(user_id: str, title: str) -> Optional[str]:
    now = _now()
    res = conversations().insert_one(
        {"user_id": user_id, "title": title[:60], "created_at": now, "updated_at": now, "messages": []}
    )
    return str(res.inserted_id)


def list_conversations(user_id: str) -> List[Dict[str, Any]]:
    docs = conversations().find({"user_id": user_id}).sort("updated_at", -1).limit(200)
    return [_ser_conversation(d, with_messages=False) for d in docs]


def get_conversation(conv_id: str, user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    oid = _to_oid(conv_id)
    if oid is None:
        return None
    query: Dict[str, Any] = {"_id": oid}
    if user_id is not None:
        query["user_id"] = user_id
    doc = conversations().find_one(query)
    return _ser_conversation(doc, with_messages=True) if doc else None


def get_history(conv_id: str, user_id: str, limit: int = 10) -> List[Dict[str, str]]:
    doc = get_conversation(conv_id, user_id=user_id)
    if not doc:
        return []
    msgs = doc.get("messages", [])[-limit:]
    return [
        {"role": m.get("role", ""), "content": m.get("content", "")}
        for m in msgs
        if m.get("role") in ("user", "assistant")
    ]


def append_message(
    user_id: str,
    conv_id: Optional[str],
    role: str,
    content: str,
    citations: Optional[List[Dict[str, Any]]] = None,
    risk_disclosure: Optional[List[Dict[str, Any]]] = None,
    question_for_title: Optional[str] = None,
) -> Optional[str]:
    """追加一条消息；conv_id 为空或不属于该用户时新建会话。返回会话 id。"""
    msg: Dict[str, Any] = {"role": role, "content": content, "created_at": _now()}
    if citations is not None:
        msg["citations"] = citations
    if risk_disclosure is not None:
        msg["risk_disclosure"] = risk_disclosure
    now = _now()
    oid = _to_oid(conv_id) if conv_id else None
    if oid is not None and conversations().find_one({"_id": oid, "user_id": user_id}):
        conversations().update_one(
            {"_id": oid, "user_id": user_id},
            {"$push": {"messages": msg}, "$set": {"updated_at": now}},
        )
        return conv_id
    title = (question_for_title or content or "新会话")[:30]
    res = conversations().insert_one(
        {"user_id": user_id, "title": title, "created_at": now, "updated_at": now, "messages": [msg]}
    )
    return str(res.inserted_id)


def delete_conversation(conv_id: str, user_id: str) -> bool:
    oid = _to_oid(conv_id)
    if oid is None:
        return False
    res = conversations().delete_one({"_id": oid, "user_id": user_id})
    return res.deleted_count > 0


# ---------------- 文档 ----------------

def create_document(data: Dict[str, Any]) -> str:
    now = _now()
    doc = {
        "title": data.get("title", ""),
        "doc_type": data.get("doc_type", ""),
        "issuer": data.get("issuer", ""),
        "doc_date": data.get("doc_date", ""),
        "filename": data.get("filename", ""),
        "stored_path": data.get("stored_path", ""),
        "size": data.get("size", 0),
        "sha256": data.get("sha256", ""),
        "status": "processing",
        "error": None,
        "chunk_count": 0,
        "warnings": data.get("warnings", []),
        "uploaded_by": data.get("uploaded_by", ""),
        "created_at": now,
        "updated_at": now,
    }
    res = documents().insert_one(doc)
    return str(res.inserted_id)


def update_document(doc_id: str, fields: Dict[str, Any]) -> None:
    oid = _to_oid(doc_id)
    if oid is None:
        return
    fields = dict(fields)
    fields["updated_at"] = _now()
    documents().update_one({"_id": oid}, {"$set": fields})


def get_document(doc_id: str) -> Optional[Dict[str, Any]]:
    oid = _to_oid(doc_id)
    if oid is None:
        return None
    doc = documents().find_one({"_id": oid})
    return _ser_document(doc) if doc else None


def get_document_raw(doc_id: str) -> Optional[Dict[str, Any]]:
    oid = _to_oid(doc_id)
    if oid is None:
        return None
    return documents().find_one({"_id": oid})


def list_documents() -> List[Dict[str, Any]]:
    docs = documents().find({}).sort("created_at", -1).limit(500)
    return [_ser_document(d) for d in docs]


def find_document_by_sha(sha256: str) -> Optional[Dict[str, Any]]:
    doc = documents().find_one({"sha256": sha256, "status": {"$ne": "failed"}})
    return _ser_document(doc) if doc else None


def delete_document(doc_id: str) -> bool:
    oid = _to_oid(doc_id)
    if oid is None:
        return False
    res = documents().delete_one({"_id": oid})
    return res.deleted_count > 0
