"""RAG 核心：多轮改写、检索、重排、上下文组装、流式生成。"""
import logging
from typing import Any, Dict, Iterator, List, Optional, Tuple

from . import config, llm, prompts, vectorstore
from .schemas import NOT_FOUND_ANSWER

logger = logging.getLogger("fin_kb.rag")

SNIPPET_LEN = 600


def rewrite_question(question: str, history: List[Dict[str, str]]) -> str:
    """多轮改写为独立检索问题；失败返回原问题。"""
    if not history or not config.llm_configured():
        return question
    lines = []
    for m in history[-config.HISTORY_LIMIT :]:
        role = "用户" if m.get("role") == "user" else "助手"
        content = (m.get("content") or "").strip()
        if len(content) > 300:
            content = content[:300] + "…"
        lines.append(f"{role}：{content}")
    if not lines:
        return question
    try:
        rewritten = llm.chat_completion(
            [
                {"role": "system", "content": "你是问题改写助手，只输出改写后的问题。"},
                {"role": "user", "content": prompts.REWRITE_PROMPT.format(history="\n".join(lines), question=question)},
            ],
            max_tokens=200,
        )
        rewritten = rewritten.strip().strip('"').strip("“”")
        if rewritten and len(rewritten) <= 500:
            return rewritten
    except Exception as e:  # noqa: BLE001
        logger.warning("多轮改写失败，使用原问题: %s", e)
    return question


def _snippet(text: str, n: int = SNIPPET_LEN) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[:n] + "…"


def _rerank_text(chunk: Dict[str, Any]) -> str:
    """重排时给块文本附上文档标题与章节路径，帮助重排模型理解表格/段落的语境。"""
    head = " ".join(x for x in (chunk.get("title", ""), chunk.get("section", "")) if x)
    text = chunk.get("text", "")
    return f"《{head}》\n{text}" if head else text


def _rerank_query(query: str) -> str:
    """重排输入使用“核心问题”：去掉问题开头的“公司名称：XXX，/公司全称：XXX，”等前缀。

    文档语境已经通过每块的《标题｜章节》前缀提供给重排模型；问题里再重复公司名会让
    所有含公司名的块（封面、释义、股东名册等）都显得相关，稀释真正命中数据块的排序。
    """
    import re as _re

    core = _re.sub(r"^\s*(?:公司名称|公司全称|企业名称|公司)[：:]\s*[^，,。；;]+[，,、]\s*", "", query or "")
    return core.strip() or query


def generate_hypothetical_document(question: str) -> str:
    """HyDE：让 LLM 生成一段假设性回答（假想文档），用于向量检索。失败返回空字符串。"""
    if not config.llm_configured():
        return ""
    try:
        text = llm.chat_completion(
            [
                {"role": "system", "content": prompts.HYDE_PROMPT},
                {"role": "user", "content": prompts.HYDE_USER_TEMPLATE.format(question=question)},
            ],
            max_tokens=config.HYDE_MAX_TOKENS,
        )
        return (text or "").strip()[:1500]
    except Exception as e:  # noqa: BLE001
        logger.warning("HyDE 生成假设性文档失败，跳过: %s", e)
        return ""


def hyde_search(
    question: str,
    filter_expr: str = "",
    top_k: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """HyDE 假设性文档检索：生成假设性答案 → 向量检索 → 返回候选块（失败返回空列表）。"""
    if not config.HYDE_ENABLED:
        return []
    hypo = generate_hypothetical_document(question)
    if not hypo:
        return []
    try:
        hvec = llm.embed_query(hypo)
        hits = vectorstore.dense_search(
            query_vector=hvec,
            top_k=top_k or config.HYDE_TOP_K,
            filter_expr=filter_expr,
        )
        for h in hits:
            h["hyde"] = True
        logger.info("HyDE 假设性文档检索：生成 %d 字，命中 %d 条", len(hypo), len(hits))
        return hits
    except Exception as e:  # noqa: BLE001
        logger.warning("HyDE 检索失败，跳过: %s", e)
        return []


def _merge_candidates(
    base: List[Dict[str, Any]],
    extra: List[Dict[str, Any]],
    max_total: int,
) -> List[Dict[str, Any]]:
    """合并混合检索候选与 HyDE 候选：按 id 去重，base 在前，extra 补充在后。"""
    merged: List[Dict[str, Any]] = []
    seen = set()
    for c in base + extra:
        cid = c.get("id")
        if cid in seen:
            continue
        seen.add(cid)
        merged.append(c)
        if len(merged) >= max_total:
            break
    return merged


def retrieve(
    query: str,
    top_k: Optional[int] = None,
    filter_expr: str = "",
    use_hyde: bool = True,
) -> List[Dict[str, Any]]:
    """混合检索（稠密 + BM25 + RRF）→ HyDE 假设性文档检索 → 合并候选 → 重排。

    - 混合检索返回 RRF 排序候选；
    - 开启 HyDE 时，用 LLM 生成假设性答案并做稠密向量检索，结果与混合检索候选去重合并后一起重排；
    - 重排结果之外，额外保留 RRF 融合排序的前 2 名（去重），避免重排模型在长查询上
      误判时把词面/语义强匹配的块丢掉。
    """
    qvec = llm.embed_query(query)
    candidates = vectorstore.hybrid_search(
        query_text=query,
        query_vector=qvec,
        top_k=top_k or config.RETRIEVE_TOP_K,
        filter_expr=filter_expr,
    )
    if use_hyde:
        hyde_hits = hyde_search(query, filter_expr=filter_expr)
        if hyde_hits:
            candidates = _merge_candidates(candidates, hyde_hits, (top_k or config.RETRIEVE_TOP_K) + config.HYDE_TOP_K)
    if not candidates:
        return []
    docs_text = [_rerank_text(c) for c in candidates]
    rerank_q = _rerank_query(query)
    # 对所有候选重排打分（而不是只取前 N），以便：
    # 1) 取分数最高且 ≥ RERANK_MIN_SCORE 的前 RERANK_TOP_N 个；
    # 2) 对 RRF 保底块也要求分数与 Top1 接近，避免低相关块混入上下文。
    reranked_full = llm.rerank(rerank_q, docs_text, len(candidates))
    if reranked_full is not None:
        score_by_index = {r["index"]: r["relevance_score"] for r in reranked_full}
        ranked = sorted(reranked_full, key=lambda x: x["relevance_score"], reverse=True)
        out: List[Dict[str, Any]] = []
        seen = set()
        for r in ranked:
            idx = r["index"]
            if idx < 0 or idx >= len(candidates):
                continue
            if r["relevance_score"] < config.RERANK_MIN_SCORE:
                continue
            if len(out) >= config.RERANK_TOP_N:
                break
            item = dict(candidates[idx])
            item["relevance_score"] = r["relevance_score"]
            out.append(item)
            seen.add(candidates[idx].get("id"))
        # 保底：重排有命中结果时，额外保留 RRF 前 2 名（若尚未入选且重排分数与 Top1 接近）；
        # 若重排全部低于阈值则视为未找到，不做保底。
        if out:
            top_score = out[0]["relevance_score"]
            for pos, c in enumerate(candidates[:2]):
                if c.get("id") in seen:
                    continue
                sc = score_by_index.get(pos)
                if sc is None or sc < max(config.RERANK_MIN_SCORE, 0.5 * top_score):
                    continue
                item = dict(c)
                item["relevance_score"] = sc
                item["rrf_kept"] = True
                out.append(item)
                seen.add(c.get("id"))
        return out
    # 降级：沿用融合排序前 N
    fallback = candidates[: config.RERANK_TOP_N]
    for c in fallback:
        c["relevance_score"] = None
    return fallback


def _table_header_key(text: str) -> str:
    """取表格块的表头行（第一行以 | 开头的文字），用于判断两个块是否属于同一张表。"""
    for ln in (text or "").splitlines():
        if ln.strip().startswith("|"):
            return "".join(ln.split())
    return ""


def expand_table_chunks(chunks: List[Dict[str, Any]], limit: int = 8) -> List[Dict[str, Any]]:
    """对表格块做邻块扩展：同文档同页、chunk_index 相邻的表格块可能是同一张表的续块，一并带入。
    同时，若同页相邻块是图片块（文档配图），也一并带入，让回答能够展示图片链接。

    只带出“同一张表”的续块：相邻表格块的表头行必须与命中块一致；
    同一页上其它表格（如表头不同）不会被带入，避免稀释检索精度。
    """
    if not chunks:
        return chunks
    existing = {c.get("id") for c in chunks}
    extra: List[Dict[str, Any]] = []
    for c in chunks:
        if c.get("kind") not in ("table", "image"):
            continue
        doc_id = c.get("doc_id") or ""
        idx = int(c.get("chunk_index", 0) or 0)
        page = int(c.get("page", 0) or 0)
        cur_header = _table_header_key(c.get("text", "")) if c.get("kind") == "table" else ""
        for r in vectorstore.query_by_doc_page(doc_id, page, idx, delta=1):
            if r.get("kind") not in ("table", "image"):
                continue
            if r.get("kind") == "table":
                # 只有表头相同的相邻表格块才视为同一张表的续块
                if not cur_header or _table_header_key(r.get("text", "")) != cur_header:
                    continue
            cid = vectorstore.make_chunk_id(r["doc_id"], r["chunk_index"])
            if cid in existing:
                continue
            item = dict(r)
            item["id"] = cid
            item["relevance_score"] = None
            item["table_neighbor"] = True
            extra.append(item)
            existing.add(cid)
            if len(extra) >= limit:
                return chunks + extra
    return chunks + extra


def build_citations(chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    citations: List[Dict[str, Any]] = []
    for i, ch in enumerate(chunks, start=1):
        citations.append(
            {
                "index": i,
                "doc_id": ch.get("doc_id", ""),
                "title": ch.get("title", ""),
                "doc_type": ch.get("doc_type", ""),
                "section": ch.get("section", "") or "",
                "page": int(ch.get("page", 0) or 0),
                "snippet": _snippet(ch.get("text", "")),
                "text": ch.get("text", ""),
                "relevance_score": ch.get("relevance_score"),
            }
        )
    return citations


def public_citations(citations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {k: v for k, v in c.items() if k in ("index", "doc_id", "title", "doc_type", "section", "page", "snippet")}
        for c in citations
    ]


def filter_citations_by_answer(answer: str, citations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """只保留回答正文中实际引用到的 [n] 对应的来源，避免展示未被使用的引用。"""
    if not answer or not citations:
        return []
    import re as _re

    used = set()
    for m in _re.findall(r"\[(\d{1,3})\]", answer):
        used.add(int(m))
    if not used:
        return []
    return [c for c in citations if c.get("index") in used]


def retrieve_risk_disclosure(query: str) -> List[Dict[str, Any]]:
    if not prompts.needs_risk_disclosure(query):
        return []
    try:
        filter_expr = vectorstore.build_filter(doc_types=["风险揭示"])
        chunks = retrieve(query, top_k=10, filter_expr=filter_expr, use_hyde=False)
        items = []
        for ch in chunks[: config.RISK_TOP_N]:
            items.append(
                {
                    "doc_id": ch.get("doc_id", ""),
                    "title": ch.get("title", ""),
                    "section": ch.get("section", "") or "",
                    "page": int(ch.get("page", 0) or 0),
                    "snippet": _snippet(ch.get("text", ""), 400),
                }
            )
        return items
    except Exception as e:  # noqa: BLE001
        logger.warning("风险揭示检索失败（忽略）: %s", e)
        return []


def prepare(
    question: str,
    history: Optional[List[Dict[str, str]]] = None,
    doc_types: Optional[List[str]] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    issuer: Optional[str] = None,
) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]]]:
    """准备阶段：改写 → 检索 → 引用 → 风险揭示。返回 (search_query, citations, risk_items)。"""
    history = history or []
    search_query = rewrite_question(question, history)
    filter_expr = vectorstore.build_filter(doc_types=doc_types, date_from=date_from, date_to=date_to, issuer=issuer)
    chunks = retrieve(search_query, filter_expr=filter_expr)
    chunks = expand_table_chunks(chunks)
    citations = build_citations(chunks)
    risk_items = retrieve_risk_disclosure(search_query)
    return search_query, citations, risk_items


def generate_stream(question: str, citations: List[Dict[str, Any]]) -> Iterator[str]:
    """调用 LLM 流式生成。"""
    user_msg = prompts.build_user_message(question, citations)
    messages = [
        {"role": "system", "content": prompts.SYSTEM_PROMPT},
        {"role": "user", "content": user_msg},
    ]
    yield from llm.chat_stream(messages)
