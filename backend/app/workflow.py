"""LangGraph 工作流：把 RAG 问答链路编排为 StateGraph。

节点复用 `rag.py` 中的现有函数，不重写检索/生成逻辑：
    START → rewrite → retrieve →（有错误 → END）→ risk → generate →（有错误 → END）→ finalize → END

- 节点通过 `langgraph.config.get_stream_writer()` 发出自定义事件
  （status / token / citations / risk / error），由 main.py 的 `_chat_events`
  以 `stream(..., stream_mode=["custom", "updates"])` 消费后转成 SSE。
- `rag.prepare()` / `rag.generate_stream()` 保持不变，供 `evalaute.py` 等直接调用。
"""
import logging
from typing import Any, Dict, Iterator, List, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from . import prompts, rag, vectorstore
from .schemas import NOT_FOUND_ANSWER

logger = logging.getLogger("fin_kb.workflow")

RISK_PUBLIC_KEYS = ("doc_id", "title", "section", "page", "snippet")


class ChatState(TypedDict, total=False):
    # 输入
    question: str
    history: List[Dict[str, str]]
    doc_types: List[str]
    date_from: str
    date_to: str
    issuer: str
    # 中间结果
    search_query: str
    citations: List[Dict[str, Any]]
    pub_citations: List[Dict[str, Any]]
    public_risk: List[Dict[str, Any]]
    answer: str
    used_citations: List[Dict[str, Any]]
    refused: bool
    not_found: bool
    error: str


def _emit(payload: Dict[str, Any]) -> None:
    """向事件流发送自定义事件（未在 stream 上下文内调用时静默忽略）。"""
    try:
        get_stream_writer()(payload)
    except Exception:  # noqa: BLE001
        logger.debug("stream writer 不可用，忽略事件: %s", payload.get("type"))


# ---------------- 节点 ----------------

def node_rewrite(state: ChatState) -> Dict[str, Any]:
    """多轮改写 → 独立检索问题。"""
    _emit({"type": "status", "stage": "retrieving", "message": "正在检索知识库…"})
    question = state.get("question", "")
    search_query = rag.rewrite_question(question, state.get("history") or [])
    return {"search_query": search_query}


def node_retrieve(state: ChatState) -> Dict[str, Any]:
    """混合检索 → （HyDE → 合并）→ 重排 → 表格邻块扩展 → 引用组装。"""
    try:
        filter_expr = vectorstore.build_filter(
            doc_types=state.get("doc_types"),
            date_from=state.get("date_from"),
            date_to=state.get("date_to"),
            issuer=state.get("issuer"),
        )
        chunks = rag.retrieve(state.get("search_query", ""), filter_expr=filter_expr)
        chunks = rag.expand_table_chunks(chunks)
        citations = rag.build_citations(chunks)
    except Exception as e:  # noqa: BLE001
        logger.exception("检索失败")
        _emit({"type": "error", "message": f"检索失败：{e}"})
        return {"error": f"retrieve: {e}"}
    return {
        "citations": citations,
        "pub_citations": rag.public_citations(citations),
    }


def node_risk(state: ChatState) -> Dict[str, Any]:
    """风险揭示（命中产品/基金类关键词时检索“风险揭示”文档）。"""
    try:
        risk_items = rag.retrieve_risk_disclosure(state.get("search_query", ""))
    except Exception as e:  # noqa: BLE001
        logger.warning("风险揭示检索失败（忽略）: %s", e)
        risk_items = []
    public_risk = [{k: r.get(k, "") for k in RISK_PUBLIC_KEYS} for r in risk_items]
    return {"public_risk": public_risk}


def node_generate(state: ChatState) -> Dict[str, Any]:
    """流式生成回答；逐段发出 token 事件。"""
    # 即使没有检索到资料也调用 LLM：由系统提示词判断是“拒答投资建议类问题”还是“知识库中未找到”
    _emit({"type": "status", "stage": "generating", "message": "正在生成回答…"})
    citations = state.get("citations") or []
    question = state.get("question", "")
    answer_parts: List[str] = []
    try:
        for delta in rag.generate_stream(question, citations):
            answer_parts.append(delta)
            _emit({"type": "token", "text": delta})
    except Exception as e:  # noqa: BLE001
        logger.exception("生成失败")
        if citations:
            _emit({"type": "error", "message": f"生成失败：{e}"})
            return {"error": f"generate: {e}"}
        answer_parts = [NOT_FOUND_ANSWER]
        _emit({"type": "token", "text": NOT_FOUND_ANSWER})
    return {"answer": "".join(answer_parts).strip()}


def node_finalize(state: ChatState) -> Dict[str, Any]:
    """过滤未使用的引用，判定拒答/未找到，并发出 citations / risk 事件。"""
    answer = state.get("answer", "")
    pub_citations = state.get("pub_citations") or []
    public_risk = state.get("public_risk") or []
    used_citations = rag.filter_citations_by_answer(answer, pub_citations)
    _emit({"type": "citations", "citations": used_citations})
    _emit({"type": "risk", "risk_disclosure": public_risk})
    refused = prompts.looks_like_refusal(answer)
    not_found = (not refused) and prompts.looks_like_not_found(answer)
    return {"used_citations": used_citations, "refused": refused, "not_found": not_found}


# ---------------- 路由 ----------------

def _route_after_retrieve(state: ChatState) -> str:
    return END if state.get("error") else "risk"


def _route_after_generate(state: ChatState) -> str:
    return END if state.get("error") else "finalize"


def _build_graph():
    graph = StateGraph(ChatState)
    graph.add_node("rewrite", node_rewrite)
    graph.add_node("retrieve", node_retrieve)
    graph.add_node("risk", node_risk)
    graph.add_node("generate", node_generate)
    graph.add_node("finalize", node_finalize)
    graph.add_edge(START, "rewrite")
    graph.add_edge("rewrite", "retrieve")
    graph.add_conditional_edges("retrieve", _route_after_retrieve, {"risk": "risk", END: END})
    graph.add_edge("risk", "generate")
    graph.add_conditional_edges("generate", _route_after_generate, {"finalize": "finalize", END: END})
    graph.add_edge("finalize", END)
    return graph.compile()


_workflow = None


def get_workflow():
    """懒加载并缓存编译后的工作流。"""
    global _workflow
    if _workflow is None:
        _workflow = _build_graph()
    return _workflow


def stream_events(initial_state: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    """运行工作流并产出统一事件（供非 SSE 调用方复用）。

    产出两类事件：
    - {"event": "status"|"token"|"citations"|"risk"|"error", "data": {...}}
    - {"event": "done", "data": 最终 state 摘要}
    """
    final_state: Dict[str, Any] = {}
    for mode, data in get_workflow().stream(initial_state, stream_mode=["custom", "updates"]):
        if mode == "custom":
            yield {"event": data.get("type", ""), "data": {k: v for k, v in data.items() if k != "type"}}
        elif mode == "updates":
            for node_update in (data or {}).values():
                if isinstance(node_update, dict):
                    final_state.update(node_update)
    if final_state.get("error"):
        yield {"event": "error_end", "data": {"error": final_state["error"]}}
        return
    yield {
        "event": "done",
        "data": {
            "answer": final_state.get("answer", ""),
            "used_citations": final_state.get("used_citations", []),
            "public_risk": final_state.get("public_risk", []),
            "refused": bool(final_state.get("refused")),
            "not_found": bool(final_state.get("not_found")),
        },
    }
