"""集中配置：所有可配置项从 .env 读取。"""
import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
# 配置来源优先级：系统/进程环境变量 > 项目根目录 .env（仅本地兜底）。
# load_dotenv 默认 override=False，系统环境变量已设置时不会被 .env 覆盖，
# 因此 API Key 等敏感项可放在系统环境变量中，无需写入 .env。
# .env 已被 .gitignore 忽略，切勿把真实 Key 提交到代码仓库。
load_dotenv(PROJECT_ROOT / ".env")


def _get(name: str, default: str = "") -> str:
    v = os.getenv(name)
    return v.strip() if v is not None else default


def _get_int(name: str, default: int) -> int:
    try:
        return int(_get(name, str(default)))
    except ValueError:
        return default


def _get_float(name: str, default: float) -> float:
    try:
        return float(_get(name, str(default)))
    except ValueError:
        return default


# 云端模型服务
LLM_BASE_URL = _get("LLM_BASE_URL", "https://api.siliconflow.cn/v1")
LLM_API_KEY = _get("LLM_API_KEY")
LLM_MODEL = _get("LLM_MODEL", "deepseek-ai/DeepSeek-V3")
LLM_TEMPERATURE = _get_float("LLM_TEMPERATURE", 0.2)

EMBEDDING_BASE_URL = _get("EMBEDDING_BASE_URL", LLM_BASE_URL)
EMBEDDING_API_KEY = _get("EMBEDDING_API_KEY", LLM_API_KEY)
EMBEDDING_MODEL = _get("EMBEDDING_MODEL", "BAAI/bge-m3")
EMBEDDING_DIM = _get_int("EMBEDDING_DIM", 1024)

RERANK_BASE_URL = _get("RERANK_BASE_URL", LLM_BASE_URL)
RERANK_API_KEY = _get("RERANK_API_KEY", LLM_API_KEY)
RERANK_MODEL = _get("RERANK_MODEL", "BAAI/bge-reranker-v2-m3")

# MongoDB
MONGO_URI = _get("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB = _get("MONGO_DB", "fin_kb")

# MinIO 对象存储（文档内嵌图片）
MINIO_ENDPOINT = _get("MINIO_ENDPOINT", "")
MINIO_ACCESS_KEY = _get("MINIO_ACCESS_KEY", "")
MINIO_SECRET_KEY = _get("MINIO_SECRET_KEY", "")
MINIO_BUCKET = _get("MINIO_BUCKET_NAME", _get("MINIO_BUCKET", "knowledge-base-files-new"))
MINIO_SECURE = _get("MINIO_SECURE", "false").lower() in ("1", "true", "yes")
# 图片对外可访问的基础地址（浏览器访问用）。留空则按 http://<MINIO_ENDPOINT>/<bucket>/<object> 拼接
MINIO_PUBLIC_BASE_URL = _get("MINIO_PUBLIC_BASE_URL", "")


def minio_public_base() -> str:
    if MINIO_PUBLIC_BASE_URL:
        return MINIO_PUBLIC_BASE_URL.rstrip("/")
    scheme = "https" if MINIO_SECURE else "http"
    return f"{scheme}://{MINIO_ENDPOINT}" if MINIO_ENDPOINT else ""

# Milvus 向量库
# MILVUS_URL 非空时连接远程 Milvus（Standalone/分布式，如 http://192.168.10.170:19530）；
# 留空时回退为本地 Milvus Lite 文件库（MILVUS_DB_PATH）
MILVUS_URL = _get("MILVUS_URL", "")
MILVUS_TOKEN = _get("MILVUS_TOKEN", "")
# BM25 全文检索分析器：远程 Milvus 2.5.x 用 "chinese"，本地 Milvus Lite 用 "jieba"
MILVUS_ANALYZER = _get("MILVUS_ANALYZER", "chinese" if MILVUS_URL else "jieba")

# 本地存储（相对路径基于项目根目录解析）
MILVUS_DB_PATH = str((PROJECT_ROOT / _get("MILVUS_DB_PATH", "data/milvus/fin_kb.db")).resolve())
UPLOAD_DIR = str((PROJECT_ROOT / _get("UPLOAD_DIR", "data/uploads")).resolve())
MAX_FILE_SIZE_MB = _get_int("MAX_FILE_SIZE_MB", 50)
MAX_FILE_SIZE = MAX_FILE_SIZE_MB * 1024 * 1024

# 检索参数
RETRIEVE_TOP_K = _get_int("RETRIEVE_TOP_K", 20)
RERANK_TOP_N = _get_int("RERANK_TOP_N", 5)
RERANK_MIN_SCORE = _get_float("RERANK_MIN_SCORE", 0.05)
RISK_TOP_N = _get_int("RISK_TOP_N", 3)
HISTORY_LIMIT = _get_int("HISTORY_LIMIT", 10)

# HyDE（假设性文档检索）：在混合检索之后，用 LLM 生成假设性答案再检索一次，与混合检索结果融合后重排
HYDE_ENABLED = _get("HYDE_ENABLED", "true").lower() in ("1", "true", "yes", "on")
HYDE_TOP_K = _get_int("HYDE_TOP_K", 5)            # HyDE 检索保留的候选块数
HYDE_MAX_TOKENS = _get_int("HYDE_MAX_TOKENS", 300)  # 假设性答案最大生成长度

# 服务
HOST = _get("HOST", "0.0.0.0")
PORT = _get_int("PORT", 8000)

# 管理员账号（可选；不配置时首个注册用户自动成为管理员）
ADMIN_USERNAME = _get("ADMIN_USERNAME", "")
ADMIN_PASSWORD = _get("ADMIN_PASSWORD", "")

# 前端构建产物目录
FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"


def llm_configured() -> bool:
    return bool(LLM_API_KEY) and "请填写" not in LLM_API_KEY


def embedding_configured() -> bool:
    return bool(EMBEDDING_API_KEY) and "请填写" not in EMBEDDING_API_KEY
