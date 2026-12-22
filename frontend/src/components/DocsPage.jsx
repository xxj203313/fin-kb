import React, { useEffect, useRef, useState } from "react";
import { api } from "../api.js";

const STATUS_TEXT = {
  processing: "处理中…",
  done: "已入库",
  failed: "失败",
};

function formatSize(n) {
  if (!n) return "-";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(2)} MB`;
}

export default function DocsPage({ meta, isAdmin }) {
  const [docs, setDocs] = useState([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(false);

  // 上传表单
  const [file, setFile] = useState(null);
  const [docType, setDocType] = useState("");
  const [title, setTitle] = useState("");
  const [docDate, setDocDate] = useState("");
  const [issuer, setIssuer] = useState("");
  const [force, setForce] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [confirmDialog, setConfirmDialog] = useState(null); // {message, code}
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef(null);

  // 块预览
  const [previewDoc, setPreviewDoc] = useState(null);
  const [chunks, setChunks] = useState([]);
  const [chunksTotal, setChunksTotal] = useState(0);
  const [chunksLoading, setChunksLoading] = useState(false);

  const docTypes = meta?.doc_types || ["年报", "基金", "政策", "用户FAQ", "风险揭示"];
  const rules = meta?.format_rules || [];

  const refresh = async () => {
    try {
      const data = await api.listDocuments();
      setDocs(data.items || []);
    } catch (e) {
      setError(e.message);
    }
  };

  useEffect(() => {
    refresh();
  }, []);

  // 有处理中的文档时轮询
  useEffect(() => {
    const hasProcessing = docs.some((d) => d.status === "processing");
    if (!hasProcessing) return;
    const timer = setInterval(refresh, 1500);
    return () => clearInterval(timer);
  }, [docs]);

  const pickFile = (f) => {
    if (!f) return;
    setFile(f);
    setNotice("");
    setError("");
  };

  const onDrop = (e) => {
    e.preventDefault();
    setDragOver(false);
    const f = e.dataTransfer.files && e.dataTransfer.files[0];
    pickFile(f);
  };

  const doUpload = async (isForce) => {
    if (!file) {
      setError("请先选择文件");
      return;
    }
    if (!docType) {
      setError("请选择文档类型：年报 / 基金 / 政策 / 用户FAQ / 风险揭示");
      return;
    }
    setError("");
    setNotice("");
    setUploading(true);
    try {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("doc_type", docType);
      fd.append("title", title.trim());
      fd.append("doc_date", docDate.trim());
      fd.append("issuer", issuer.trim());
      fd.append("force", isForce ? "true" : "false");
      const res = await api.uploadDocument(fd);
      setNotice(
        `《${res.title || file.name}》已提交，正在后台解析入库…${res.warnings && res.warnings.length ? "（" + res.warnings.join("；") + "）" : ""}`
      );
      setFile(null);
      setTitle("");
      setDocDate("");
      setIssuer("");
      setForce(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
      await refresh();
    } catch (e) {
      if (e.status === 409) {
        setConfirmDialog({ message: e.message, code: e.code });
      } else {
        setError(e.message);
      }
    } finally {
      setUploading(false);
    }
  };

  const confirmForce = () => {
    setConfirmDialog(null);
    setForce(true);
    doUpload(true);
  };

  const removeDoc = async (doc) => {
    if (!window.confirm(`确定删除文档《${doc.title || doc.filename}》吗？删除后其全部向量块将不可检索。`)) return;
    try {
      await api.deleteDocument(doc.id);
      setNotice(`已删除《${doc.title || doc.filename}》`);
      await refresh();
    } catch (e) {
      setError(e.message);
    }
  };

  const openPreview = async (doc) => {
    setPreviewDoc(doc);
    setChunks([]);
    setChunksLoading(true);
    try {
      const data = await api.getDocumentChunks(doc.id);
      setChunks(data.items || []);
      setChunksTotal(data.total || 0);
    } catch (e) {
      setError(e.message);
    } finally {
      setChunksLoading(false);
    }
  };

  return (
    <div className="docs-layout">
      <section className="panel">
        <div className="panel-title">金融文档导入格式要求</div>
        <ul className="rules">
          {rules.map((r, i) => (
            <li key={i}>{r}</li>
          ))}
        </ul>
      </section>

      {isAdmin && (
      <section className="panel">
        <div className="panel-title">上传文档</div>
        <div
          className={`dropzone ${dragOver ? "drag-over" : ""}`}
          onDragOver={(e) => {
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={onDrop}
          onClick={() => fileInputRef.current && fileInputRef.current.click()}
        >
          {file ? (
            <div>
              <strong>{file.name}</strong>（{formatSize(file.size)}）
              <div className="muted small">点击可重新选择文件</div>
            </div>
          ) : (
            <div>
              拖拽文件到此处，或点击选择文件
              <div className="muted small">
                支持 PDF / DOCX / XLSX / CSV / MD / TXT / HTML，单个不超过 {meta?.max_file_size_mb || 50}MB
              </div>
            </div>
          )}
          <input
            ref={fileInputRef}
            type="file"
            style={{ display: "none" }}
            onChange={(e) => pickFile(e.target.files && e.target.files[0])}
          />
        </div>

        <div className="form-grid">
          <label className="form-item">
            <span className="form-label">文档类型 <span className="required">*</span></span>
            <select className="input" value={docType} onChange={(e) => setDocType(e.target.value)}>
              <option value="">请选择类型</option>
              {docTypes.map((t) => (
                <option key={t} value={t}>
                  {t}
                </option>
              ))}
            </select>
          </label>
          <label className="form-item">
            <span className="form-label">标题（可选，留空自动提取）</span>
            <input className="input" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="自动从文档首页提取" />
          </label>
          <label className="form-item">
            <span className="form-label">文档日期（可选，如 2026-04-24 或 2026）</span>
            <input className="input" value={docDate} onChange={(e) => setDocDate(e.target.value)} placeholder="自动提取" />
          </label>
          <label className="form-item">
            <span className="form-label">发行方（可选）</span>
            <input className="input" value={issuer} onChange={(e) => setIssuer(e.target.value)} placeholder="如：XX基金 / XX公司" />
          </label>
        </div>

        <div className="upload-actions">
          <button className="btn btn-primary" onClick={() => doUpload(force)} disabled={uploading}>
            {uploading ? "上传中…" : "上传并导入"}
          </button>
          {force && <span className="warn-text">已勾选强制导入（忽略扫描件/重复警告）</span>}
        </div>
        {error && <div className="error-bar">{error}</div>}
        {notice && <div className="notice-bar">{notice}</div>}
      </section>
      )}
      {!isAdmin && (
        <section className="panel">
          <div className="muted small">当前账号为普通用户，仅可查看已入库文档；上传与删除文档需要管理员权限。</div>
        </section>
      )}

      <section className="panel">
        <div className="panel-head">
          <div className="panel-title">已入库文档（{docs.length}）</div>
          <button className="btn btn-ghost" onClick={refresh}>
            刷新
          </button>
        </div>
        <table className="doc-table">
          <thead>
            <tr>
              <th>标题</th>
              <th>类型</th>
              <th>日期</th>
              <th>发行方</th>
              <th>大小</th>
              <th>块数</th>
              <th>图片数</th>
              <th>状态</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {docs.length === 0 && (
              <tr>
                <td colSpan={9} className="muted" style={{ textAlign: "center", padding: 24 }}>
                  暂无文档
                </td>
              </tr>
            )}
            {docs.map((d) => (
              <tr key={d.id}>
                <td className="doc-title-cell" title={d.filename}>
                  {d.title || d.filename}
                  {d.warnings && d.warnings.length > 0 && <span className="warn-badge">⚠</span>}
                </td>
                <td>
                  <span className="type-badge">{d.doc_type}</span>
                </td>
                <td>{d.doc_date || "-"}</td>
                <td>{d.issuer || "-"}</td>
                <td>{formatSize(d.size)}</td>
                <td>{d.chunk_count || 0}</td>
                <td>{d.image_count || 0}</td>
                <td>
                  <span className={`status status-${d.status}`}>{STATUS_TEXT[d.status] || d.status}</span>
                  {d.status === "failed" && d.error && <div className="fail-reason">{d.error}</div>}
                </td>
                <td className="doc-actions">
                  <button className="btn btn-small" onClick={() => openPreview(d)} disabled={d.status !== "done"}>
                    查看
                  </button>
                  {isAdmin && (
                    <button className="btn btn-small btn-danger" onClick={() => removeDoc(d)}>
                      删除
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      {confirmDialog && (
        <div className="modal-mask">
          <div className="modal">
            <div className="modal-title">导入确认</div>
            <div className="modal-body">{confirmDialog.message}</div>
            <div className="modal-actions">
              <button className="btn" onClick={() => setConfirmDialog(null)}>
                取消
              </button>
              <button className="btn btn-primary" onClick={confirmForce}>
                仍然导入
              </button>
            </div>
          </div>
        </div>
      )}

      {previewDoc && (
        <div className="modal-mask" onClick={() => setPreviewDoc(null)}>
          <div className="modal modal-large" onClick={(e) => e.stopPropagation()}>
            <div className="modal-title">
              块预览：{previewDoc.title || previewDoc.filename}（显示前 {chunks.length} 块 / 共 {chunksTotal} 块）
            </div>
            <div className="modal-body chunk-list">
              {chunksLoading && <div className="muted">加载中…</div>}
              {!chunksLoading && chunks.length === 0 && <div className="muted">暂无块</div>}
              {chunks.map((c) => (
                <div key={c.chunk_index} className="chunk-item">
                  <div className="chunk-meta">
                    #{c.chunk_index} · {c.kind === "table" ? "表格" : "文本"}
                    {c.section ? ` · ${c.section}` : ""}
                    {c.page > 0 ? ` · 第 ${c.page} 页` : ""}
                  </div>
                  <pre className="chunk-text">{c.text}</pre>
                </div>
              ))}
            </div>
            <div className="modal-actions">
              <button className="btn" onClick={() => setPreviewDoc(null)}>
                关闭
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
