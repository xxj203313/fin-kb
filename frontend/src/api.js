// 后端 API 封装

const TOKEN_KEY = "fin_kb_token";

export function getToken() {
  return localStorage.getItem(TOKEN_KEY) || "";
}

export function setToken(token) {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

function authHeaders(extra = {}) {
  const token = getToken();
  return token ? { ...extra, Authorization: `Bearer ${token}` } : extra;
}

async function request(url, options = {}) {
  const opts = { ...options, headers: authHeaders(options.headers || {}) };
  const resp = await fetch(url, opts);
  let data = null;
  try {
    data = await resp.json();
  } catch {
    data = null;
  }
  if (!resp.ok) {
    const err = new Error((data && data.detail) || `请求失败（${resp.status}）`);
    err.status = resp.status;
    err.code = data && data.code;
    if (resp.status === 401) {
      window.dispatchEvent(new CustomEvent("fin-kb-unauthorized"));
    }
    throw err;
  }
  return data;
}

export const api = {
  meta: () => request("/api/meta"),
  health: () => request("/api/health"),

  register: (username, password) =>
    request("/api/auth/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    }),
  login: (username, password) =>
    request("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    }),
  logout: () => request("/api/auth/logout", { method: "POST" }),
  me: () => request("/api/auth/me"),

  listConversations: () => request("/api/conversations"),
  getConversation: (id) => request(`/api/conversations/${id}`),
  deleteConversation: (id) => request(`/api/conversations/${id}`, { method: "DELETE" }),

  listDocuments: () => request("/api/documents"),
  getDocument: (id) => request(`/api/documents/${id}`),
  getDocumentChunks: (id) => request(`/api/documents/${id}/chunks`),
  deleteDocument: (id) => request(`/api/documents/${id}`, { method: "DELETE" }),

  uploadDocument: (formData) =>
    request("/api/documents/upload", { method: "POST", body: formData }),
};

/**
 * 流式问答：POST /api/chat/stream，解析 SSE。
 * handlers: { onStatus, onToken, onCitations, onRisk, onDone, onError }
 * 返回 AbortController 供取消。
 */
export function streamChat(payload, handlers) {
  const controller = new AbortController();

  (async () => {
    try {
      const resp = await fetch("/api/chat/stream", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify(payload),
        signal: controller.signal,
      });
      if (!resp.ok) {
        let detail = `请求失败（${resp.status}）`;
        try {
          const d = await resp.json();
          if (d && d.detail) detail = d.detail;
        } catch {}
        if (resp.status === 401) {
          window.dispatchEvent(new CustomEvent("fin-kb-unauthorized"));
        }
        handlers.onError && handlers.onError(detail);
        return;
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      let eventName = "";
      let dataLines = [];

      const dispatch = () => {
        if (!eventName && dataLines.length === 0) return;
        const raw = dataLines.join("\n");
        let data = null;
        try {
          data = raw ? JSON.parse(raw) : null;
        } catch {
          data = { text: raw };
        }
        switch (eventName) {
          case "status":
            handlers.onStatus && handlers.onStatus(data);
            break;
          case "token":
            handlers.onToken && handlers.onToken(data.text || "");
            break;
          case "citations":
            handlers.onCitations && handlers.onCitations(data.citations || []);
            break;
          case "risk":
            handlers.onRisk && handlers.onRisk(data.risk_disclosure || []);
            break;
          case "done":
            handlers.onDone && handlers.onDone(data);
            break;
          case "error":
            handlers.onError && handlers.onError((data && data.message) || "未知错误");
            break;
          default:
            break;
        }
        eventName = "";
        dataLines = [];
      };

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buffer.indexOf("\n")) >= 0) {
          const line = buffer.slice(0, idx).replace(/\r$/, "");
          buffer = buffer.slice(idx + 1);
          if (line === "") {
            dispatch();
          } else if (line.startsWith("event:")) {
            eventName = line.slice(6).trim();
          } else if (line.startsWith("data:")) {
            dataLines.push(line.slice(5).trim());
          }
        }
      }
      dispatch();
    } catch (e) {
      if (e.name !== "AbortError") {
        handlers.onError && handlers.onError(e.message || "网络错误");
      }
    }
  })();

  return controller;
}
