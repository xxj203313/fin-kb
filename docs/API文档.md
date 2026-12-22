# API 文档

> 版本：v1.0　｜　日期：2026-12-21　｜　Base URL：`http://localhost:8000`

所有接口返回 JSON（流式接口为 `text/event-stream`）。错误统一格式：

```json
{ "detail": "错误说明" }
```

## 0. 认证（v1.1 新增：多人访问）

除 `/api/health`、`/api/meta`、`/api/auth/register`、`/api/auth/login` 外，所有接口都需要在请求头携带：

```
Authorization: Bearer <token>
```

未登录/令牌失效返回 `401`；普通用户访问管理员接口返回 `403`。详见 [多用户与权限设计.md](./多用户与权限设计.md)。

### POST `/api/auth/register`
```json
{ "username": "alice", "password": "secret123" }
```
响应 `200`：`{ "token": "...", "user": { "id": "...", "username": "alice", "role": "user" } }`
说明：**首个注册用户自动成为管理员**（`role: "admin"`）；用户名 3–32 字符，密码至少 6 位；用户名已存在返回 400。

### POST `/api/auth/login`
```json
{ "username": "alice", "password": "secret123" }
```
响应 `200`：`{ "token": "...", "user": {...} }`；错误返回 `401`。

### POST `/api/auth/logout`
吊销当前 token，返回 `{ "ok": true }`。

### GET `/api/auth/me`
返回 `{ "user": { "id": "...", "username": "alice", "role": "user" } }`。

## 1. 元信息

### GET `/api/meta`
返回文档类型列表与导入格式要求（前端用于渲染下拉框与格式清单）。

```json
{
  "doc_types": ["年报", "基金", "政策", "用户FAQ", "风险揭示"],
  "supported_extensions": [".pdf", ".docx", ".xlsx", ".csv", ".md", ".txt", ".html", ".htm"],
  "max_file_size_mb": 50,
  "format_rules": [
    "支持 PDF、DOCX、XLSX、CSV、Markdown、TXT、HTML 格式",
    "PDF 必须是文字型（可选中文字），扫描件/图片型 PDF 无法提取文字，会被拒绝",
    "..."
  ]
}
```

## 2. 问答

### POST `/api/chat/stream`
流式问答（SSE）。请求体：

```json
{
  "question": "2025年营业收入是多少？",
  "conversation_id": "可选，已有会话的 id",
  "doc_types": ["可选，限定检索的文档类型"],
  "date_from": "可选，YYYY 或 YYYY-MM-DD",
  "date_to": "可选",
  "issuer": "可选"
}
```

SSE 事件序列：

| event | data（JSON） | 说明 |
|---|---|---|
| `status` | `{"stage": "retrieving", "message": "正在检索知识库…"}` | 检索中 |
| `status` | `{"stage": "generating", "message": "正在生成回答…"}` | 开始生成 |
| `token` | `{"text": "根据"}` | 增量文本 |
| `citations` | `{"citations": [{"index":1,"doc_id":"...","title":"2025 年年度报告","doc_type":"年报","section":"第二节 ...","page":8,"snippet":"..."}]}` | 引用列表（仅包含回答正文中实际引用的 `[n]` 对应来源） |
| `risk` | `{"risk_disclosure": [{"doc_id":"...","title":"风险揭示书","section":"...","page":1,"snippet":"..."}]}` | 风险揭示卡片（可能为空数组） |
| `done` | `{"conversation_id":"...","answer":"全文","not_found":false,"refused":false}` | 结束 |
| `error` | `{"message": "生成失败：..."}` | 出错 |

示例：

```
event: status
data: {"stage":"retrieving","message":"正在检索知识库…"}

event: token
data: {"text":"根据"}

event: citations
data: {"citations":[...]}

event: done
data: {"conversation_id":"675...","answer":"...","not_found":false,"refused":false}
```

说明：
- 未传 `conversation_id` 时服务端新建会话并在 `done` 中返回 id。
- 多轮改写使用服务端保存的该会话最近 10 条消息。
- 无检索结果时不调用 LLM，直接输出 `not_found=true` 的固定话术。

### GET `/api/conversations`
会话列表（仅当前登录用户的会话，按更新时间倒序）。

```json
{ "items": [ { "id": "...", "title": "2025年营业收入是多少", "created_at": "...", "updated_at": "...", "message_count": 4 } ] }
```

### GET `/api/conversations/{id}`
会话详情（含全部消息、引用、风险揭示）。仅可访问本人会话，否则 `404`。

### DELETE `/api/conversations/{id}`
删除会话（仅本人会话）。返回 `{ "ok": true }`。

## 3. 文档管理

> 权限：`GET /api/documents*` 需登录（普通用户可查看列表与块预览）；`POST /api/documents/upload` 与 `DELETE /api/documents/{id}` **仅管理员**（否则 403）。

### POST `/api/documents/upload`
`multipart/form-data` 上传并异步导入。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `file` | file | 是 | 文档文件 |
| `doc_type` | string | 是 | 年报 / 基金 / 政策 / 用户FAQ / 风险揭示 |
| `title` | string | 否 | 不传则自动提取 |
| `doc_date` | string | 否 | 不传则自动提取 |
| `issuer` | string | 否 | 不传则自动提取 |
| `force` | bool | 否 | 遇到“疑似扫描件”警告时强制导入，默认 false |

响应 `200`：

```json
{ "id": "...", "status": "processing", "title": "2025 年年度报告", "doc_type": "年报", "warnings": [] }
```

校验失败返回 `400` 或 `409`：

```json
{ "detail": "无法从文档中提取任何文字（可能是图片或扫描件），请上传文字型文档" }
```

| 状态码 | 场景 |
|---|---|
| 400 | 格式不支持 / 文件过大 / 缺 doc_type / 加密 PDF / 空文本 |
| 409 | 疑似扫描件且未勾选 `force`（响应体带 `code: "scan_suspected"`） |
| 409 | sha256 重复且未勾选 `force`（响应体带 `code: "duplicate"`） |

> 实现约定：409 响应体为 `{"detail": "...", "code": "scan_suspected" | "duplicate"}`，前端据此弹出确认框，用户确认后带 `force=true` 重传。

### GET `/api/documents`
已入库文档列表（按创建时间倒序）。

```json
{ "items": [ { "id": "...", "title": "...", "doc_type": "年报", "issuer": "...", "doc_date": "...", "filename": "...", "size": 2054785, "status": "done", "chunk_count": 187, "error": null, "warnings": [], "created_at": "..." } ] }
```

### GET `/api/documents/{id}`
单个文档详情（含状态；前端导入进度轮询用）。

### GET `/api/documents/{id}/chunks`
该文档的块预览（最多返回前 50 块）。

```json
{ "items": [ { "chunk_index": 0, "kind": "text", "section": "重要提示", "page": 2, "text": "……" } ] }
```

### DELETE `/api/documents/{id}`
删除文档：删除 MongoDB 记录、Milvus 中 `doc_id == id` 的全部向量、原始上传文件。返回 `{ "ok": true }`。

## 4. 健康检查

### GET `/api/health`
```json
{ "status": "ok", "milvus": true, "mongo": true, "llm_configured": true, "embedding_configured": true, "minio_configured": true, "minio": true }
```
