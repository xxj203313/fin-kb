import React, { useEffect, useState } from "react";
import { api, getToken, setToken } from "./api.js";
import ChatPage from "./components/ChatPage.jsx";
import DocsPage from "./components/DocsPage.jsx";
import LoginPage from "./components/LoginPage.jsx";

export default function App() {
  const [user, setUser] = useState(null);
  const [checking, setChecking] = useState(true);
  const [tab, setTab] = useState("chat");
  const [meta, setMeta] = useState(null);
  const [health, setHealth] = useState(null);

  useEffect(() => {
    api.meta().then(setMeta).catch(() => {});
    api.health().then(setHealth).catch(() => {});
    const onUnauthorized = () => {
      setToken("");
      setUser(null);
    };
    window.addEventListener("fin-kb-unauthorized", onUnauthorized);
    (async () => {
      if (getToken()) {
        try {
          const data = await api.me();
          setUser(data.user);
        } catch {
          setToken("");
        }
      }
      setChecking(false);
    })();
    return () => window.removeEventListener("fin-kb-unauthorized", onUnauthorized);
  }, []);

  const logout = async () => {
    try {
      await api.logout();
    } catch {}
    setToken("");
    setUser(null);
  };

  if (checking) {
    return <div className="login-wrap">正在加载…</div>;
  }
  if (!user) {
    return <LoginPage onLogin={(u) => setUser(u)} />;
  }

  const isAdmin = user.role === "admin";

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">金融知识库问答助手</div>
        <nav className="tabs">
          <button className={`tab ${tab === "chat" ? "active" : ""}`} onClick={() => setTab("chat")}>
            智能问答
          </button>
          <button className={`tab ${tab === "docs" ? "active" : ""}`} onClick={() => setTab("docs")}>
            知识库{isAdmin ? "管理" : ""}
          </button>
        </nav>
        <div className="health">
          {health && (
            <>
              <span className={`dot ${health.milvus ? "ok" : "bad"}`} title="Milvus 向量库" />
              <span className="health-label">向量库</span>
              <span className={`dot ${health.mongo ? "ok" : "bad"}`} title="MongoDB" />
              <span className="health-label">MongoDB</span>
              <span className={`dot ${health.llm_configured ? "ok" : "bad"}`} title="云端模型配置" />
              <span className="health-label">模型</span>
              <span className={`dot ${health.minio ? "ok" : "bad"}`} title="MinIO 图片存储" />
              <span className="health-label">MinIO</span>
            </>
          )}
          <span className="user-chip" title={isAdmin ? "管理员" : "普通用户"}>
            {user.username}
            {isAdmin ? "（管理员）" : ""}
          </span>
          <button className="btn btn-ghost btn-small" onClick={logout}>
            退出
          </button>
        </div>
      </header>
      {tab === "chat" ? <ChatPage meta={meta} /> : <DocsPage meta={meta} isAdmin={isAdmin} />}
    </div>
  );
}
