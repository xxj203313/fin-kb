"""FastAPI 应用入口：API 路由、SSE 问答、静态文件托管。"""
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

if __package__ in (None, ""):
    # 允许直接以脚本方式运行：python backend/app/main.py（或 IDE 的运行按钮）。
    # 将项目根目录加入 sys.path 并设置包名，使下方的相对导入可用。
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "backend.app"

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, config, db, ingest, llm, rag, storage, vectorstore
from .schemas import (
    DISCLAIMER,
    DOC_TYPES,
    FORMAT_RULES,
    NOT_FOUND_ANSWER,
    SUPPORTED_EXTENSIONS,
    ChatRequest,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("fin_kb")

app = FastAPI(title="金融知识库问答助手", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:8000", "http://127.0.0.1:8000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def _startup() -> None:
    try:
        vectorstore.get_client()
    except Exception as e:  # noqa: BLE001
        logger.warning("Milvus 初始化失败: %s", e)
    if db.ping():
        db.init_indexes()
        auth.ensure_admin()
    else:
        logger.warning("MongoDB 不可用，请先启动 MongoDB（docker compose up -d）")
    if not config.llm_configured():
        logger.warning("未配置 LLM_API_KEY，请在 .env 中填写硅基流动 API Key")


# ---------------- 认证 ----------------

class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=32)
    password: str = Field(..., min_length=6, max_length=128)


class LoginRequest(BaseModel):
    username: str
    password: str


def _public_user(u: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": u.get("id") or str(u.get("_id", "")), "username": u["username"], "role": u.get("role", "user")}


@app.post("/api/auth/register")
def register(req: RegisterRequest) -> Dict[str, Any]:
    _require_mongo()
    try:
        is_first = auth.first_user_becomes_admin()
        user = auth.create_user(req.username, req.password, role="admin" if is_first else "user")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    token = auth.create_token(user["id"])
    return {"token": token, "user": user}


@app.post("/api/auth/login")
def login(req: LoginRequest) -> Dict[str, Any]:
    _require_mongo()
    user = auth.authenticate(req.username, req.password)
    if not user:
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    token = auth.create_token(user["id"])
    return {"token": token, "user": user}


@app.post("/api/auth/logout")
def logout(request: Request) -> Dict[str, Any]:
    token = auth._extract_token(request)
    if token:
        auth.revoke_token(token)
    return {"ok": True}


@app.get("/api/auth/me")
def me(user: Dict[str, Any] = Depends(auth.current_user)) -> Dict[str, Any]:
    return {"user": user}


# ---------------- 元信息 ----------------

@app.get("/api/meta")
def get_meta() -> Dict[str, Any]:
    return {
        "doc_types": DOC_TYPES,
        "supported_extensions": SUPPORTED_EXTENSIONS,
        "max_file_size_mb": config.MAX_FILE_SIZE_MB,
        "format_rules": FORMAT_RULES,
        "disclaimer": DISCLAIMER,
    }


@app.get("/api/health")
def health() -> Dict[str, Any]:
    milvus_ok = False
    try:
        milvus_ok = vectorstore.is_ready()
    except Exception:  # noqa: BLE001
        milvus_ok = False
    return {
        "status": "ok" if (milvus_ok and db.is_available()) else "degraded",
        "milvus": milvus_ok,
        "mongo": db.is_available(),
        "llm_configured": config.llm_configured(),
        "embedding_configured": config.embedding_configured(),
        "minio_configured": storage.configured(),
        "minio": storage.ping() if storage.configured() else False,
    }


# ---------------- 问答 ----------------

def _sse(event: str, data: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _chat_events(req: ChatRequest, user: Dict[str, Any]) -> Iterator[str]:
    user_id = user["id"]
    conv_id = req.conversation_id
    history: List[Dict[str, str]] = []
    if conv_id and db.is_available():
        try:
            history = db.get_history(conv_id, user_id, config.HISTORY_LIMIT)
        except Exception as e:  # noqa: BLE001
            logger.warning("读取历史失败: %s", e)

    yield _sse("status", {"stage": "retrieving", "message": "正在检索知识库…"})
    try:
        search_query, citations, risk_items = rag.prepare(
            req.question,
            history=history,
            doc_types=req.doc_types,
            date_from=req.date_from,
            date_to=req.date_to,
            issuer=req.issuer,
        )
    except Exception as e:  # noqa: BLE001
        logger.exception("检索失败")
        yield _sse("error", {"message": f"检索失败：{e}"})
        return

    pub_citations = rag.public_citations(citations)
    public_risk = [
        {k: r.get(k, "") for k in ("doc_id", "title", "section", "page", "snippet")} for r in risk_items
    ]

    from .prompts import looks_like_not_found, looks_like_refusal

    # 即使没有检索到资料也调用 LLM：由系统提示词判断是“拒答投资建议类问题”还是“知识库中未找到”
    yield _sse("status", {"stage": "generating", "message": "正在生成回答…"})
    answer_parts: List[str] = []
    try:
        for delta in rag.generate_stream(req.question, citations):
            answer_parts.append(delta)
            yield _sse("token", {"text": delta})
    except Exception as e:  # noqa: BLE001
        logger.exception("生成失败")
        if citations:
            yield _sse("error", {"message": f"生成失败：{e}"})
            return
        answer_parts = [NOT_FOUND_ANSWER]
        yield _sse("token", {"text": NOT_FOUND_ANSWER})
    answer = "".join(answer_parts).strip()
    # 只保留回答正文中实际引用到的来源（避免出现回答里没用到的引用卡片）
    used_citations = rag.filter_citations_by_answer(answer, pub_citations)
    yield _sse("citations", {"citations": used_citations})
    yield _sse("risk", {"risk_disclosure": public_risk})

    refused = looks_like_refusal(answer)
    not_found = (not refused) and looks_like_not_found(answer)

    new_id = conv_id
    if db.is_available():
        try:
            stored_citations = [
                {k: v for k, v in c.items() if k in ("index", "doc_id", "title", "doc_type", "section", "page", "snippet")}
                for c in used_citations
            ]
            new_id = db.append_message(user_id, conv_id, "user", req.question, question_for_title=req.question)
            new_id = db.append_message(user_id, new_id, "assistant", answer, citations=stored_citations, risk_disclosure=public_risk)
        except Exception as e:  # noqa: BLE001
            logger.warning("保存会话失败: %s", e)

    yield _sse(
        "done",
        {
            "conversation_id": new_id or "",
            "answer": answer,
            "not_found": not_found,
            "refused": refused,
        },
    )


@app.post("/api/chat/stream")
def chat_stream(req: ChatRequest, user: Dict[str, Any] = Depends(auth.current_user)) -> StreamingResponse:
    if not config.llm_configured():
        raise HTTPException(status_code=503, detail="未配置 LLM_API_KEY，请在 .env 中填写硅基流动 API Key 后重启服务")
    if not config.embedding_configured():
        raise HTTPException(status_code=503, detail="未配置 EMBEDDING_API_KEY，请在 .env 中填写后重启服务")
    return StreamingResponse(
        _chat_events(req, user),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


# ---------------- 会话 ----------------

def _require_mongo() -> None:
    if not db.is_available():
        raise HTTPException(status_code=503, detail="MongoDB 不可用，请先启动 MongoDB（docker compose up -d）")


@app.get("/api/conversations")
def list_conversations(user: Dict[str, Any] = Depends(auth.current_user)) -> Dict[str, Any]:
    _require_mongo()
    return {"items": db.list_conversations(user["id"])}


@app.get("/api/conversations/{conv_id}")
def get_conversation(conv_id: str, user: Dict[str, Any] = Depends(auth.current_user)) -> Dict[str, Any]:
    _require_mongo()
    conv = db.get_conversation(conv_id, user_id=user["id"])
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    return conv


@app.delete("/api/conversations/{conv_id}")
def delete_conversation(conv_id: str, user: Dict[str, Any] = Depends(auth.current_user)) -> Dict[str, Any]:
    _require_mongo()
    ok = db.delete_conversation(conv_id, user["id"])
    if not ok:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"ok": True}


# ---------------- 文档管理 ----------------

@app.post("/api/documents/upload")
async def upload_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    doc_type: str = Form(""),
    title: str = Form(""),
    doc_date: str = Form(""),
    issuer: str = Form(""),
    force: bool = Form(False),
    user: Dict[str, Any] = Depends(auth.admin_user),
) -> JSONResponse:
    _require_mongo()
    filename = file.filename or "file"
    content = await file.read()
    try:
        ext = ingest.validate_upload(filename, len(content), doc_type)
    except ingest.IngestError as e:
        return JSONResponse(status_code=e.status, content={"detail": e.message, "code": e.code})

    # 保存临时文件用于快速检查
    stored_path, safe_name, sha = ingest.save_upload(content, filename)

    try:
        inspect = ingest.quick_inspect(stored_path, ext)
    except ingest.IngestError as e:
        return JSONResponse(status_code=e.status, content={"detail": e.message, "code": e.code})

    if inspect.get("error"):
        return JSONResponse(status_code=400, content={"detail": inspect["error"], "code": "empty_text"})

    warnings: List[str] = []
    if inspect.get("warning"):
        if not force:
            return JSONResponse(
                status_code=409,
                content={"detail": inspect["warning"], "code": "scan_suspected"},
            )
        warnings.append("疑似扫描件，已强制导入")

    dup = db.find_document_by_sha(sha)
    if dup and not force:
        return JSONResponse(
            status_code=409,
            content={
                "detail": f"知识库中已存在内容相同的文档《{dup.get('title') or dup.get('filename')}》，是否仍要导入？",
                "code": "duplicate",
            },
        )

    doc_id = db.create_document(
        {
            "title": title.strip(),
            "doc_type": doc_type,
            "issuer": issuer.strip(),
            "doc_date": doc_date.strip(),
            "filename": safe_name,
            "stored_path": stored_path,
            "size": len(content),
            "sha256": sha,
            "warnings": warnings,
            "uploaded_by": user.get("username", ""),
        }
    )
    background_tasks.add_task(ingest.process_document, doc_id)
    doc = db.get_document(doc_id) or {}
    return JSONResponse(
        {
            "id": doc_id,
            "status": "processing",
            "title": doc.get("title", ""),
            "doc_type": doc_type,
            "warnings": warnings,
        }
    )


@app.get("/api/documents")
def list_documents(user: Dict[str, Any] = Depends(auth.current_user)) -> Dict[str, Any]:
    _require_mongo()
    return {"items": db.list_documents()}


@app.get("/api/documents/{doc_id}")
def get_document(doc_id: str, user: Dict[str, Any] = Depends(auth.current_user)) -> Dict[str, Any]:
    _require_mongo()
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在")
    return doc


@app.get("/api/documents/{doc_id}/chunks")
def get_document_chunks(
    doc_id: str, limit: int = Query(50, ge=1, le=200), user: Dict[str, Any] = Depends(auth.current_user)
) -> Dict[str, Any]:
    _require_mongo()
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在")
    rows = vectorstore.list_chunks_by_doc(doc_id, limit=limit)
    items = [
        {
            "chunk_index": r.get("chunk_index", 0),
            "kind": r.get("kind", "text"),
            "section": r.get("section", ""),
            "page": r.get("page", 0),
            "text": r.get("text", ""),
        }
        for r in rows
    ]
    return {"items": items, "total": doc.get("chunk_count", len(items))}


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: str, user: Dict[str, Any] = Depends(auth.admin_user)) -> Dict[str, Any]:
    _require_mongo()
    try:
        ok = ingest.delete_document(doc_id)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"删除失败：{e}") from e
    if not ok:
        raise HTTPException(status_code=404, detail="文档不存在")
    return {"ok": True}


# ---------------- 前端静态文件托管 ----------------

_dist = config.FRONTEND_DIST
if (_dist / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(_dist / "assets")), name="assets")


@app.get("/{full_path:path}")
def serve_spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="接口不存在")
    index = _dist / "index.html"
    if index.exists():
        candidate = _dist / full_path
        if full_path and candidate.is_file() and str(candidate.resolve()).startswith(str(_dist.resolve())):
            return FileResponse(str(candidate))
        return FileResponse(str(index))
    return JSONResponse(
        status_code=200,
        content={"message": "后端已启动，但前端尚未构建。请在 frontend 目录执行 npm install && npm run build。"},
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=config.HOST, port=config.PORT)
