"""MinIO 对象存储：上传文档内嵌图片并生成可公开访问的 URL。"""
import hashlib
import io
import logging
import re
from typing import Dict, List, Optional, Tuple

from . import config

logger = logging.getLogger("fin_kb.storage")

_client = None

_EXT_BY_CTYPE = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/gif": "gif",
    "image/bmp": "bmp",
    "image/webp": "webp",
    "image/tiff": "tiff",
    "image/x-emf": "emf",
    "image/x-wmf": "wmf",
    "image/svg+xml": "svg",
}


def configured() -> bool:
    return bool(config.MINIO_ENDPOINT and config.MINIO_ACCESS_KEY and config.MINIO_SECRET_KEY and config.MINIO_BUCKET)


def get_client():
    global _client
    if _client is None:
        from minio import Minio

        _client = Minio(
            config.MINIO_ENDPOINT,
            access_key=config.MINIO_ACCESS_KEY,
            secret_key=config.MINIO_SECRET_KEY,
            secure=config.MINIO_SECURE,
        )
    return _client


def ping() -> bool:
    try:
        if not configured():
            return False
        get_client().list_buckets()
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("MinIO 不可用: %s", e)
        return False


def ensure_bucket() -> None:
    """确保存储桶存在；不存在则创建。不修改已有桶的策略。"""
    client = get_client()
    if not client.bucket_exists(config.MINIO_BUCKET):
        client.make_bucket(config.MINIO_BUCKET)
        logger.info("已创建 MinIO 存储桶：%s", config.MINIO_BUCKET)


def public_url(object_name: str) -> str:
    from urllib.parse import quote

    encoded = quote(object_name, safe="/")
    return f"{config.minio_public_base().rstrip('/')}/{config.MINIO_BUCKET}/{encoded}"


def url_to_object_name(url: str) -> Optional[str]:
    """从公开 URL 反解出对象名（用于替换/清理）。"""
    from urllib.parse import unquote

    prefix = f"{config.minio_public_base().rstrip('/')}/{config.MINIO_BUCKET}/"
    if not url or not url.startswith(prefix):
        return None
    return unquote(url[len(prefix):])


def sanitize_folder(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|]+', "_", (name or "").strip())
    name = re.sub(r"\s+", "_", name)
    return name.strip("._")[:80] or "document"


def upload_image(
    data: bytes,
    content_type: str,
    doc_title: str,
    page: int = 0,
    chunk_index: Optional[int] = None,
) -> Optional[str]:
    """上传一张图片到 MinIO，返回可公开访问的 URL；失败返回 None。

    对象路径：{文档标题}/{页面或块}_{sha256前16位}.{ext}
    """
    if not configured() or not data:
        return None
    ctype = (content_type or "image/png").lower().split(";")[0].strip()
    ext = _EXT_BY_CTYPE.get(ctype, "png")
    digest = hashlib.sha256(data).hexdigest()[:16]
    folder = sanitize_folder(doc_title)
    prefix = f"p{page}" if page else (f"c{chunk_index}" if chunk_index is not None else "img")
    object_name = f"{folder}/{prefix}_{digest}.{ext}"
    try:
        ensure_bucket()
        client = get_client()
        client.put_object(
            config.MINIO_BUCKET,
            object_name,
            io.BytesIO(data),
            length=len(data),
            content_type=ctype,
        )
        return public_url(object_name)
    except Exception as e:  # noqa: BLE001
        logger.warning("上传图片到 MinIO 失败 %s: %s", object_name, e)
        return None


def upload_images(
    images: List[Dict],
    doc_title: str,
    page: int = 0,
    chunk_index: Optional[int] = None,
) -> List[str]:
    """批量上传；images 元素为 {"data": bytes, "content_type": str}。返回成功上传的 URL 列表。"""
    urls: List[str] = []
    for im in images:
        url = upload_image(im.get("data", b""), im.get("content_type", ""), doc_title, page=page, chunk_index=chunk_index)
        if url:
            urls.append(url)
    return urls


def delete_prefix(prefix: str) -> int:
    """删除某前缀下的所有对象（用于删除文档时清理其图片）。返回删除数量。"""
    if not configured():
        return 0
    count = 0
    try:
        client = get_client()
        if not client.bucket_exists(config.MINIO_BUCKET):
            return 0
        objects = client.list_objects(config.MINIO_BUCKET, prefix=prefix, recursive=True)
        for obj in objects:
            try:
                client.remove_object(config.MINIO_BUCKET, obj.object_name)
                count += 1
            except Exception as e:  # noqa: BLE001
                logger.warning("删除 MinIO 对象失败 %s: %s", obj.object_name, e)
    except Exception as e:  # noqa: BLE001
        logger.warning("清理 MinIO 图片失败 prefix=%s: %s", prefix, e)
    return count
