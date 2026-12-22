import React, { useEffect, useRef, useState } from "react";
import { api, streamChat } from "../api.js";

const DOC_TYPES = ["年报", "基金", "政策", "用户FAQ", "风险揭示"];

/** 把回答文本中的 [n] 渲染为可点击上标；Markdown 图片语法渲染为图片 + 可复制的链接 */
function renderAnswer(text, citations, onCiteClick) {
  if (!text) return null;
  const parts = [];
  // 先按 Markdown 图片语法拆分
  const imgRe = /!\[([^\]]*)\]\(([^)]+)\)/g;
  const segments = [];
  let lastIdx = 0;
  let im;
  while ((im = imgRe.exec(text)) !== null) {
    if (im.index > lastIdx) segments.push({ type: "text", value: text.slice(lastIdx, im.index) });
    segments.push({ type: "image", alt: im[1] || "图片", url: im[2] });
    lastIdx = im.index + im[0].length;
  }
  if (lastIdx < text.length) segments.push({ type: "text", value: text.slice(lastIdx) });

  let key = 0;
  const pushTextWithCites = (str) => {
    const re = /\[(\d{1,3})\]/g;
    let last = 0;
    let m;
    while ((m = re.exec(str)) !== null) {
      if (m.index > last) parts.push(str.slice(last, m.index));
      const n = parseInt(m[1], 10);
      const exists = citations && citations.some((c) => c.index === n);
      if (exists) {
        parts.push(
          <sup
            key={`c${key++}`}
            className="cite"
            title={`查看引用 [${n}]`}
            onClick={() => onCiteClick(n)}
          >
            [{n}]
          </sup>
        );
      } else {
        parts.push(m[0]);
      }
      last = m.index + m[0].length;
    }
    if (last < str.length) parts.push(str.slice(last));
  };

  for (const seg of segments) {
    if (seg.type === "text") {
      pushTextWithCites(seg.value);
    } else {
      parts.push(
        <span key={`img${key++}`} className="answer-image">
          <img src={seg.url} alt={seg.alt} loading="lazy" />
          <span className="answer-image-url">
            <a href={seg.url} target="_blank" rel="noreferrer">
              {seg.url}
            </a>
          </span>
        </span>
      );
    }
  }
  return parts;
}

function CitationCards({ citations, activeCite, onCiteClick }) {
  if (!citations || citations.length === 0) return null;
  return (
    <div className="citations">
      <div className="citations-title">引用来源</div>
      {citations.map((c) => (
        <div
          key={c.index}
          id={`cite-${c.index}-${c.doc_id}`}
          className={`citation-card ${activeCite === c.index ? "active" : ""}`}
          onClick={() => onCiteClick(c.index)}
        >
          <div className="citation-head">
            <span className="citation-badge">[{c.index}]</span>
            <span className="citation-type">{c.doc_type}</span>
            <span className="citation-title">{c.title}</span>
          </div>
          {c.section && <div className="citation-section">章节：{c.section}</div>}
          {c.page > 0 && <div className="citation-section">页码：第 {c.page} 页</div>}
          <div className="citation-snippet">{c.snippet}</div>
        </div>
      ))}
    </div>
  );
}

function RiskCards({ items }) {
  if (!items || items.length === 0) return null;
  return (
    <div className="risk-box">
      <div className="risk-title">⚠️ 风险揭示</div>
      {items.map((r, i) => (
        <div key={i} className="risk-item">
          <div className="risk-item-head">
            <strong>{r.title}</strong>
            {r.section && <span className="risk-section"> · {r.section}</span>}
            {r.page > 0 && <span className="risk-section"> · 第 {r.page} 页</span>}
          </div>
          <div className="risk-snippet">{r.snippet}</div>
        </div>
      ))}
    </div>
  );
}

function MessageView({ msg, disclaimer }) {
  const [activeCite, setActiveCite] = useState(null);
  const citeRefs = useRef({});

  const handleCiteClick = (n) => {
    setActiveCite(n);
    const el = document.getElementById(`cite-${n}-${(msg.citations || []).find((c) => c.index === n)?.doc_id || ""}`);
    if (el) el.scrollIntoView({ behavior: "smooth", block: "nearest" });
  };

  if (msg.role === "user") {
    return (
      <div className="msg msg-user">
        <div className="bubble bubble-user">{msg.content}</div>
      </div>
    );
  }
  return (
    <div className="msg msg-assistant">
      <div className="bubble bubble-assistant">
        {msg.error ? (
          <div className="error-text">{msg.error}</div>
        ) : (
          <>
            {msg.pending && !msg.content && (
              <div className="pending">{msg.statusMessage || "正在处理…"}</div>
            )}
            <div className="answer-text">
              {renderAnswer(msg.content || "", msg.citations || [], handleCiteClick)}
              {msg.pending && msg.content && <span className="cursor">▍</span>}
            </div>
            <RiskCards items={msg.risk_disclosure} />
            <CitationCards
              citations={msg.citations}
              activeCite={activeCite}
              onCiteClick={handleCiteClick}
            />
            {msg.content && !msg.pending && (
              <div className="disclaimer">{disclaimer || "⚠️ 以上内容仅供参考，不构成投资建议。投资有风险，决策需谨慎。"}</div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

export default function ChatPage({ meta }) {
  const [conversations, setConversations] = useState([]);
  const [activeConvId, setActiveConvId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [filters, setFilters] = useState({ doc_types: [], date_from: "", date_to: "", issuer: "" });
  const [showFilters, setShowFilters] = useState(false);
  const [error, setError] = useState("");
  const abortRef = useRef(null);
  const bottomRef = useRef(null);

  const disclaimer = meta?.disclaimer;

  const refreshConversations = async () => {
    try {
      const data = await api.listConversations();
      setConversations(data.items || []);
    } catch {
      // MongoDB 不可用时忽略
    }
  };

  useEffect(() => {
    refreshConversations();
  }, []);

  useEffect(() => {
    bottomRef.current && bottomRef.current.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  const openConversation = async (id) => {
    setActiveConvId(id);
    setError("");
    try {
      const conv = await api.getConversation(id);
      setMessages(conv.messages || []);
    } catch (e) {
      setError(e.message);
    }
  };

  const newConversation = () => {
    setActiveConvId(null);
    setMessages([]);
    setError("");
  };

  const removeConversation = async (id, e) => {
    e.stopPropagation();
    if (!window.confirm("确定删除该会话吗？")) return;
    try {
      await api.deleteConversation(id);
      if (id === activeConvId) newConversation();
      refreshConversations();
    } catch (err) {
      setError(err.message);
    }
  };

  const toggleDocType = (t) => {
    setFilters((f) => ({
      ...f,
      doc_types: f.doc_types.includes(t) ? f.doc_types.filter((x) => x !== t) : [...f.doc_types, t],
    }));
  };

  const send = () => {
    const q = input.trim();
    if (!q || sending) return;
    setError("");
    setInput("");
    setSending(true);
    const history = messages
      .filter((m) => !m.error)
      .map((m) => ({ role: m.role, content: m.content }));

    const userMsg = { role: "user", content: q };
    const assistantMsg = {
      role: "assistant",
      content: "",
      pending: true,
      statusMessage: "正在检索知识库…",
      citations: [],
      risk_disclosure: [],
    };
    setMessages((prev) => [...prev, userMsg, assistantMsg]);
    const assistantIndex = messages.length + 1;

    const updateAssistant = (patch) => {
      setMessages((prev) => {
        const next = [...prev];
        const idx = next.length - 1;
        if (idx >= 0 && next[idx].role === "assistant") {
          next[idx] = { ...next[idx], ...patch };
        }
        return next;
      });
    };

    const payload = {
      question: q,
      conversation_id: activeConvId || null,
      doc_types: filters.doc_types.length ? filters.doc_types : null,
      date_from: filters.date_from || null,
      date_to: filters.date_to || null,
      issuer: filters.issuer || null,
    };

    abortRef.current = streamChat(payload, {
      onStatus: (d) => updateAssistant({ statusMessage: d.message || "正在处理…" }),
      onToken: (text) => {
        setMessages((prev) => {
          const next = [...prev];
          const idx = next.length - 1;
          if (idx >= 0 && next[idx].role === "assistant") {
            next[idx] = { ...next[idx], content: (next[idx].content || "") + text, pending: true };
          }
          return next;
        });
      },
      onCitations: (citations) => updateAssistant({ citations }),
      onRisk: (risk_disclosure) => updateAssistant({ risk_disclosure }),
      onDone: (data) => {
        updateAssistant({ pending: false });
        setSending(false);
        if (data && data.conversation_id) setActiveConvId(data.conversation_id);
        refreshConversations();
      },
      onError: (message) => {
        updateAssistant({ pending: false, error: message });
        setSending(false);
      },
    });
  };

  const onKeyDown = (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  };

  return (
    <div className="chat-layout">
      <aside className="sidebar">
        <button className="btn btn-primary full" onClick={newConversation}>
          ＋ 新建会话
        </button>
        <div className="sidebar-title">历史会话</div>
        <div className="conv-list">
          {conversations.length === 0 && <div className="muted small">暂无历史会话</div>}
          {conversations.map((c) => (
            <div
              key={c.id}
              className={`conv-item ${c.id === activeConvId ? "active" : ""}`}
              onClick={() => openConversation(c.id)}
            >
              <span className="conv-title">{c.title || "新会话"}</span>
              <button className="conv-del" title="删除会话" onClick={(e) => removeConversation(c.id, e)}>
                ×
              </button>
            </div>
          ))}
        </div>
      </aside>

      <main className="chat-main">
        <div className="chat-header">
          <div className="chat-title">智能问答</div>
          <button className="btn btn-ghost" onClick={() => setShowFilters((v) => !v)}>
            {showFilters ? "收起筛选 ▲" : "检索筛选 ▼"}
          </button>
        </div>

        {showFilters && (
          <div className="filters">
            <div className="filter-row">
              <span className="filter-label">文档类型：</span>
              {DOC_TYPES.map((t) => (
                <label key={t} className="filter-chip">
                  <input
                    type="checkbox"
                    checked={filters.doc_types.includes(t)}
                    onChange={() => toggleDocType(t)}
                  />
                  {t}
                </label>
              ))}
            </div>
            <div className="filter-row">
              <span className="filter-label">日期：</span>
              <input
                className="input small"
                placeholder="起始，如 2024"
                value={filters.date_from}
                onChange={(e) => setFilters({ ...filters, date_from: e.target.value })}
              />
              <span>至</span>
              <input
                className="input small"
                placeholder="结束，如 2026"
                value={filters.date_to}
                onChange={(e) => setFilters({ ...filters, date_to: e.target.value })}
              />
              <span className="filter-label" style={{ marginLeft: 12 }}>发行方：</span>
              <input
                className="input small"
                placeholder="如：天际数字"
                value={filters.issuer}
                onChange={(e) => setFilters({ ...filters, issuer: e.target.value })}
              />
            </div>
          </div>
        )}

        <div className="messages">
          {messages.length === 0 && (
            <div className="empty-chat">
              <div className="empty-title">金融知识库问答助手</div>
              <div className="empty-sub">
                基于已入库的年报、基金、政策、用户FAQ、风险揭示资料回答问题，并标注引用来源。
              </div>
              <div className="empty-tips">
                试试：
                <span className="tip" onClick={() => setInput("公司2025年营业收入是多少？")}>
                  公司2025年营业收入是多少？
                </span>
                <span className="tip" onClick={() => setInput("人工智能中小企业创业支持计划的主要目标是什么？")}>
                  人工智能中小企业创业支持计划的主要目标是什么？
                </span>
              </div>
            </div>
          )}
          {messages.map((m, i) => (
            <MessageView key={i} msg={m} disclaimer={disclaimer} />
          ))}
          <div ref={bottomRef} />
        </div>

        {error && <div className="error-bar">{error}</div>}

        <div className="composer">
          <textarea
            className="composer-input"
            placeholder="输入你的问题，Enter 发送，Shift+Enter 换行"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKeyDown}
            rows={2}
            disabled={sending}
          />
          <button className="btn btn-primary" onClick={send} disabled={sending || !input.trim()}>
            {sending ? "生成中…" : "发送"}
          </button>
        </div>
      </main>
    </div>
  );
}
