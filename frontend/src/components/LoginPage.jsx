import React, { useState } from "react";
import { api, setToken } from "../api.js";

export default function LoginPage({ onLogin }) {
  const [mode, setMode] = useState("login"); // login | register
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [password2, setPassword2] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    setError("");
    if (!username.trim() || !password) {
      setError("请输入用户名和密码");
      return;
    }
    if (mode === "register" && password !== password2) {
      setError("两次输入的密码不一致");
      return;
    }
    setBusy(true);
    try {
      const data = mode === "login" ? await api.login(username, password) : await api.register(username, password);
      setToken(data.token);
      onLogin(data.user);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-wrap">
      <div className="login-card">
        <div className="login-brand">金融知识库问答助手</div>
        <div className="login-sub">面向投资者的投教与客服问答 · 带引用 · 可溯源</div>
        <div className="login-tabs">
          <button className={`login-tab ${mode === "login" ? "active" : ""}`} onClick={() => setMode("login")}>
            登录
          </button>
          <button className={`login-tab ${mode === "register" ? "active" : ""}`} onClick={() => setMode("register")}>
            注册
          </button>
        </div>
        <form onSubmit={submit} className="login-form">
          <label className="form-item">
            <span className="form-label">用户名（3–32 个字符）</span>
            <input
              className="input"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoFocus
              autoComplete="username"
            />
          </label>
          <label className="form-item">
            <span className="form-label">密码（至少 6 位）</span>
            <input
              className="input"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete={mode === "login" ? "current-password" : "new-password"}
            />
          </label>
          {mode === "register" && (
            <label className="form-item">
              <span className="form-label">确认密码</span>
              <input
                className="input"
                type="password"
                value={password2}
                onChange={(e) => setPassword2(e.target.value)}
                autoComplete="new-password"
              />
            </label>
          )}
          {error && <div className="error-bar">{error}</div>}
          <button className="btn btn-primary full login-btn" type="submit" disabled={busy}>
            {busy ? "请稍候…" : mode === "login" ? "登录" : "注册并登录"}
          </button>
        </form>
        {mode === "register" && (
          <div className="login-hint">首个注册的用户将成为管理员；之后注册的用户为普通用户（仅可问答）。</div>
        )}
      </div>
    </div>
  );
}
