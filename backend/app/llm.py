"""云端模型服务：Embedding、Rerank、Chat（OpenAI 兼容，硅基流动）。"""
import json
import logging
from typing import Any, Dict, Iterator, List, Optional

import httpx

from . import config

logger = logging.getLogger("fin_kb.llm")

TIMEOUT = httpx.Timeout(60.0, connect=10.0)


def _headers(api_key: str) -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


def embed_texts(texts: List[str]) -> List[List[float]]:
    """批量生成稠密向量。失败抛出异常。"""
    if not texts:
        return []
    if not config.embedding_configured():
        raise RuntimeError("未配置 EMBEDDING_API_KEY，请在 .env 中填写")
    url = config.EMBEDDING_BASE_URL.rstrip("/") + "/embeddings"
    vectors: List[List[float]] = []
    batch = 32
    with httpx.Client(timeout=TIMEOUT) as client:
        for i in range(0, len(texts), batch):
            part = [t[:6000] for t in texts[i : i + batch]]
            resp = client.post(
                url,
                headers=_headers(config.EMBEDDING_API_KEY),
                json={"model": config.EMBEDDING_MODEL, "input": part},
            )
            resp.raise_for_status()
            data = resp.json()
            items = sorted(data.get("data", []), key=lambda x: x.get("index", 0))
            vectors.extend([it["embedding"] for it in items])
    if len(vectors) != len(texts):
        raise RuntimeError(f"Embedding 返回数量不一致：期望 {len(texts)}，实际 {len(vectors)}")
    return vectors


def embed_query(text: str) -> List[float]:
    return embed_texts([text])[0]


def rerank(query: str, documents: List[str], top_n: int) -> Optional[List[Dict[str, Any]]]:
    """调用 Rerank；失败返回 None（由调用方降级）。"""
    if not documents:
        return []
    if not config.RERANK_API_KEY or "请填写" in config.RERANK_API_KEY:
        return None
    url = config.RERANK_BASE_URL.rstrip("/") + "/rerank"
    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            resp = client.post(
                url,
                headers=_headers(config.RERANK_API_KEY),
                json={
                    "model": config.RERANK_MODEL,
                    "query": query,
                    "documents": documents,
                    "top_n": min(top_n, len(documents)),
                    "return_documents": False,
                },
            )
            resp.raise_for_status()
            data = resp.json()
        results = data.get("results", [])
        out = []
        for r in results:
            out.append(
                {
                    "index": int(r.get("index", 0)),
                    "relevance_score": float(r.get("relevance_score", 0.0)),
                }
            )
        out.sort(key=lambda x: x["relevance_score"], reverse=True)
        return out
    except Exception as e:  # noqa: BLE001
        logger.warning("Rerank 调用失败，降级为融合排序: %s", e)
        return None


def chat_completion(messages: List[Dict[str, str]], max_tokens: int = 512) -> str:
    """非流式对话（用于多轮改写）。"""
    if not config.llm_configured():
        raise RuntimeError("未配置 LLM_API_KEY，请在 .env 中填写")
    url = config.LLM_BASE_URL.rstrip("/") + "/chat/completions"
    with httpx.Client(timeout=TIMEOUT) as client:
        resp = client.post(
            url,
            headers=_headers(config.LLM_API_KEY),
            json={
                "model": config.LLM_MODEL,
                "messages": messages,
                "temperature": 0.0,
                "max_tokens": max_tokens,
                "stream": False,
            },
        )
        resp.raise_for_status()
        data = resp.json()
    return data["choices"][0]["message"]["content"].strip()


def chat_stream(messages: List[Dict[str, str]]) -> Iterator[str]:
    """流式对话，逐段产出文本增量。"""
    if not config.llm_configured():
        raise RuntimeError("未配置 LLM_API_KEY，请在 .env 中填写")
    url = config.LLM_BASE_URL.rstrip("/") + "/chat/completions"
    payload = {
        "model": config.LLM_MODEL,
        "messages": messages,
        "temperature": config.LLM_TEMPERATURE,
        "stream": True,
    }
    with httpx.Client(timeout=httpx.Timeout(120.0, connect=10.0)) as client:
        with client.stream(
            "POST", url, headers=_headers(config.LLM_API_KEY), json=payload
        ) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line:
                    continue
                if line.startswith("data:"):
                    data = line[5:].strip()
                else:
                    data = line.strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                choices = obj.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                content = delta.get("content")
                if content:
                    yield content
