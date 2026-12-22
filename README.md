# 金融知识库问答助手（fin-kb）

面向普通投资者/客户的金融知识库问答 Web 应用：上传年报、基金、政策、用户FAQ、风险揭示等资料后，用自然语言提问即可获得**带引用、可溯源、合规**的回答。

## 功能概览

- **多人访问**：局域网内多设备通过浏览器访问（`http://<本机IP>:8000`）；开放注册 + 管理员角色（首个注册用户自动成为管理员）；普通用户可问答、查看文档列表，**仅管理员可上传/删除文档**；会话历史按用户隔离
- **智能问答**：SSE 流式输出、正文 `[1]` 引用可点击展开原文片段（文档/章节/页码/片段）、固定免责声明、命中产品/基金类问题时展示风险揭示卡片、多轮对话（会话历史存 MongoDB）
- **知识库管理**：常驻金融文档格式要求清单；拖拽上传并选择类型；上传校验（不支持的格式、加密 PDF、空文本直接拒绝；疑似扫描件/重复文件警告，可强制导入）；异步解析入库与进度展示；文档列表、块预览、删除（连带删向量）
- **检索管线**：PDF 书签目录优先切块 + 表格转 Markdown；Milvus Lite 稠密向量（bge-m3）+ BM25 全文（jieba）+ RRF 融合 + Rerank（bge-reranker-v2-m3，失败自动降级）
- **文档图片转网络地址**：导入文档时自动提取内嵌图片上传到 MinIO 公开只读桶，并将图片替换为可复制到浏览器访问的 Markdown 图片链接（`![图片](http://.../bucket/...)` + `图片链接：...`）；删除文档时同步清理 MinIO 图片
- **合规**：系统提示词约束拒答投资建议类问题；知识库无相关内容时明确回复“未找到”
- **评测**：`eval/eval.py` 一键计算检索命中率、引用正确率、拒答正确率、无答案正确率

## 技术栈

- 后端：Python 3.12 + FastAPI + pymilvus（Milvus Lite）+ pymongo + PyMuPDF / python-docx / openpyxl / BeautifulSoup + httpx
- 前端：React 18 + Vite
- 存储：Milvus（远程 Standalone，`.env` 中 `MILVUS_URL=http://192.168.10.170:19530`；留空则回退本地 Milvus Lite `data/milvus/fin_kb.db`）+ MongoDB（Docker 容器，`data/mongo`）+ 原始文件（`data/uploads`）+ MinIO（文档内嵌图片，`.env` 中配置端点与公开只读桶）
- 模型服务：硅基流动（OpenAI 兼容）：LLM `deepseek-ai/DeepSeek-V3`、Embedding `BAAI/bge-m3`、Rerank `BAAI/bge-reranker-v2-m3`

## 快速开始

### 1. 配置环境变量

复制 `.env.example` 为 `.env`，填入你的硅基流动 API Key（`LLM_API_KEY`、`EMBEDDING_API_KEY`、`RERANK_API_KEY`）。

> 也可以不写 `.env`，直接把上述变量设置为系统环境变量（推荐，更安全）：配置优先级为**系统环境变量 > `.env`**，两者同时存在时以环境变量为准。`.env`（及其它 `.env.*` 变体）已被 `.gitignore` 忽略，请勿把真实 API Key 提交到代码仓库。

### 2. 启动 MongoDB（Docker）

先启动 Docker Desktop，然后：

```powershell
docker compose up -d
```

### 3. 一键启动

```powershell
start.bat
```

`start.bat` 会：启动 MongoDB 容器 → 若无 `.venv` 则创建并安装依赖 → 启动后端（`0.0.0.0:8000`，同时托管前端构建产物），并打印本机局域网访问地址。

> 首次使用需要构建前端：`cd frontend && npm install && npm run build`（本仓库已包含构建产物 `frontend/dist`，可直接使用）。

### 3.1 在 VS Code 中启动

项目已内置 `.vscode/` 配置（`launch.json`、`tasks.json`、`settings.json`），用 VS Code 打开 `D:\fin-kb` 文件夹即可：

**方式 A：按 F5 调试后端（推荐）**
1. 先启动 Docker Desktop 并执行一次 `docker compose up -d`（或运行任务“启动 MongoDB 容器”）。
2. 左侧“运行和调试”（`Ctrl+Shift+D`）选择配置 **“后端：FastAPI (uvicorn)”**，按 `F5`。
3. 终端出现 `Uvicorn running on http://0.0.0.0:8000` 后，浏览器打开 <http://localhost:8000> 即可使用（前端已构建好并由后端托管）。断点可直接下在 `backend/app/*.py` 中。

**方式 B：任务启动**
- `Ctrl+Shift+P` → `Tasks: Run Task` → 选择 **“启动全部：MongoDB + 后端”**（或单独运行“启动 MongoDB 容器”、“启动后端（uvicorn）”、“构建前端”、“前端开发服务器（vite dev，热更新）”）。

**方式 C：终端手动**
```powershell
cd D:\fin-kb
docker compose up -d
.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
```

> 注意：如果之前用 `start.bat` 或后台方式启动过后端，8000 端口会被占用，需先停掉旧进程（`Stop-Process -Id (Get-Content "$env:TEMP\finkb.pid") -Force` 或关闭对应终端）再按 F5。
> 首次在 VS Code 中打开时，如右下角提示选择 Python 解释器，请选 `.venv\Scripts\python.exe`（`settings.json` 已默认配置）。

### 4. 多用户与管理员

- 局域网内其他设备访问 `http://<本机局域网IP>:8000`（首次启动时 Windows 防火墙弹窗请选择“允许专用网络访问”）。
- 打开页面后**注册**：首个注册的用户自动成为**管理员**，之后注册的用户为普通用户。
- 也可以在 `.env` 中填写 `ADMIN_USERNAME` / `ADMIN_PASSWORD` 预置管理员账号。
- 普通用户：问答、管理自己的会话、查看已入库文档与块预览；管理员：额外可上传/删除文档。

### 5. 导入文档

方式一：打开 <http://localhost:8000> → “知识库管理” → 拖拽上传、选择类型 → 上传并导入。

方式二：命令行：

```powershell
.venv\Scripts\python.exe scripts\import_cli.py "D:\doc\H2_AN202604241821541125_1.pdf" --type 年报
.venv\Scripts\python.exe scripts\import_cli.py "D:\doc\U1106P4T47D56324F29952DT20260904152015.pdf" --type 政策
```

## 查看 Milvus 向量库数据

向量库连接由 `.env` 决定：
- `MILVUS_URL` 非空 → 连接**远程 Milvus**（当前配置：`http://192.168.10.170:19530`，虚拟机上的 Milvus Standalone），可随时运行，无需停止后端；也可用 Attu 等图形界面连接该地址查看。
- `MILVUS_URL` 留空 → 回退本地 Milvus Lite 文件库（`data/milvus/fin_kb.db`），单进程独占，运行前需先停止后端服务。

```powershell
# 概览：集合、schema、总条数、按文档类型/块类型统计
.venv\Scripts\python.exe scripts\milvus_inspect.py

# 按文档分组统计（doc_id / 类型 / 标题 / 块数）
.venv\Scripts\python.exe scripts\milvus_inspect.py --docs

# 查看某文档的块（doc_id 或标题关键字）
.venv\Scripts\python.exe scripts\milvus_inspect.py --doc 年报 --limit 10 --full

# BM25 关键词检索（不调用 Embedding API）
.venv\Scripts\python.exe scripts\milvus_inspect.py --keyword "营业收入" --topk 5

# 混合检索 + 重排（与问答同一套检索管线，需要 Embedding/Rerank 配置）
.venv\Scripts\python.exe scripts\milvus_inspect.py --search "公司2025年营业收入" --topk 5

# 按主键查看单个块
.venv\Scripts\python.exe scripts\milvus_inspect.py --chunk 123456789
```

也可以在 Python 中直接用 pymilvus：

```python
import sys; sys.path.insert(0, r"D:\fin-kb")
from backend.app import vectorstore
client = vectorstore.get_client()
client.query("fin_kb_chunks", filter='doc_type == "年报"', output_fields=["title", "section", "page", "kind", "text"], limit=5)
```

> 想要图形界面：可安装 Attu 并连接远程 Milvus 地址 `http://192.168.10.170:19530`（Milvus Lite 本地文件无法用 Attu 打开）。

## 运行评测

> 注意：Milvus Lite 单进程独占数据库文件，运行评测前请先停止后端服务，评测完成后再启动。

```powershell
.venv\Scripts\python.exe eval\eval.py --verbose
.venv\Scripts\python.exe eval\eval.py --retrieval-only
.venv\Scripts\python.exe eval\eval.py --report eval\report.json
```

当前样例评测结果（2 份文档、20 题中 6 题待资料）：

| 指标 | 结果 |
|---|---|
| 检索命中率 | 10/10 = 100% |
| 引用正确率 | 10/10 = 100% |
| 拒答正确率 | 2/2 = 100% |
| 无答案正确率 | 2/2 = 100% |

## 目录结构

```
D:\fin-kb\
├── docs\                 开发文档（PRD、需求、架构、数据模型、格式要求、RAG 设计、合规、API、评测、开发计划、多用户与权限）
├── backend\app\          后端代码
│   ├── config.py         配置（.env）
│   ├── schemas.py        请求/响应模型与常量
│   ├── auth.py           认证与用户（注册/登录/令牌/管理员）
│   ├── db.py             MongoDB 访问层
│   ├── vectorstore.py    Milvus Lite 访问层
│   ├── llm.py            Embedding / Rerank / Chat
│   ├── parsers.py        各格式解析器
│   ├── chunker.py        切块器
│   ├── ingest.py         导入流程
│   ├── prompts.py        提示词与合规规则
│   ├── rag.py            RAG 核心
│   └── main.py           FastAPI 入口
├── frontend\             React + Vite 前端
├── scripts\import_cli.py 命令行导入
├── eval\                 评测集与评测脚本
├── data\                 运行时数据（Milvus、MongoDB、上传文件）
├── docker-compose.yml    MongoDB 容器
├── requirements.txt
└── start.bat
```

## 开发文档

- [PRD](docs/PRD.md)
- [需求说明](docs/需求说明.md)
- [架构设计](docs/架构设计.md)
- [数据模型](docs/数据模型.md)
- [文档导入格式要求](docs/文档导入格式要求.md)
- [检索与RAG设计](docs/检索与RAG设计.md)
- [合规与拒答规则](docs/合规与拒答规则.md)
- [多用户与权限设计](docs/多用户与权限设计.md)
- [API文档](docs/API文档.md)
- [评测方案](docs/评测方案.md)
- [开发计划](docs/开发计划.md)
