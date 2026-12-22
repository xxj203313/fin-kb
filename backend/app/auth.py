"""认证与用户：密码哈希、会话令牌、FastAPI 依赖。"""
import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException, Request

from . import config, db

logger = logging.getLogger("fin_kb.auth")

TOKEN_TTL_DAYS = 14


def hash_password(password: str, salt: Optional[str] = None) -> tuple:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 200_000)
    return digest.hex(), salt


def verify_password(password: str, password_hash: str, salt: str) -> bool:
    digest, _ = hash_password(password, salt)
    return secrets.compare_digest(digest, password_hash)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def create_user(username: str, password: str, role: str = "user") -> Dict[str, Any]:
    username = username.strip()
    if len(username) < 3 or len(username) > 32:
        raise ValueError("用户名长度需为 3–32 个字符")
    if len(password) < 6:
        raise ValueError("密码长度至少 6 位")
    if db.users().find_one({"username": username}):
        raise ValueError("用户名已存在")
    pw_hash, salt = hash_password(password)
    doc = {
        "username": username,
        "password_hash": pw_hash,
        "salt": salt,
        "role": role,
        "created_at": _now().isoformat(),
    }
    res = db.users().insert_one(doc)
    return {"id": str(res.inserted_id), "username": username, "role": role}


def authenticate(username: str, password: str) -> Optional[Dict[str, Any]]:
    user = db.users().find_one({"username": username.strip()})
    if not user:
        return None
    if not verify_password(password, user.get("password_hash", ""), user.get("salt", "")):
        return None
    return {"id": str(user["_id"]), "username": user["username"], "role": user.get("role", "user")}


def create_token(user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    now = _now()
    db.sessions().insert_one(
        {
            "token": token,
            "user_id": user_id,
            "created_at": now.isoformat(),
            "expires_at": now + timedelta(days=TOKEN_TTL_DAYS),
        }
    )
    return token


def revoke_token(token: str) -> None:
    db.sessions().delete_one({"token": token})


def get_user_by_token(token: str) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    sess = db.sessions().find_one({"token": token})
    if not sess:
        return None
    expires = sess.get("expires_at")
    if isinstance(expires, datetime):
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires < _now():
            db.sessions().delete_one({"token": token})
            return None
    user = db.users().find_one({"_id": db._to_oid(sess["user_id"])})
    if not user:
        return None
    return {"id": str(user["_id"]), "username": user["username"], "role": user.get("role", "user")}


def _extract_token(request: Request) -> str:
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def current_user(request: Request) -> Dict[str, Any]:
    if not db.is_available():
        raise HTTPException(status_code=503, detail="MongoDB 不可用，请先启动 MongoDB（docker compose up -d）")
    user = get_user_by_token(_extract_token(request))
    if not user:
        raise HTTPException(status_code=401, detail="未登录或登录已过期，请重新登录")
    return user


def admin_user(user: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可执行此操作")
    return user


def ensure_admin() -> None:
    """启动时初始化管理员：优先使用 .env 的 ADMIN_USERNAME / ADMIN_PASSWORD；否则首个注册用户成为管理员。"""
    try:
        if not db.is_available():
            return
        db.init_indexes()
        existing_admin = db.users().find_one({"role": "admin"})
        if existing_admin:
            return
        if config.ADMIN_USERNAME and config.ADMIN_PASSWORD:
            if db.users().find_one({"username": config.ADMIN_USERNAME}):
                return
            create_user(config.ADMIN_USERNAME, config.ADMIN_PASSWORD, role="admin")
            logger.info("已根据 .env 创建管理员账号：%s", config.ADMIN_USERNAME)
    except Exception as e:  # noqa: BLE001
        logger.warning("初始化管理员失败: %s", e)


def first_user_becomes_admin() -> bool:
    """没有任何用户时返回 True（首个注册用户设为管理员）。"""
    try:
        return db.users().count_documents({}) == 0
    except Exception:  # noqa: BLE001
        return False
