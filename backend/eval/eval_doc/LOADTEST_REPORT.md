# Locust 压测报告（2026-12-22）

压测工具：Locust 2.48.0；脚本：`backend/eval/eval_doc/locustfile.py`
被测服务：`backend/app/main.py`（`python backend/app/main.py`，监听 `0.0.0.0:8000`）
宿主环境：Windows 11，Python 3.12.7（`.venv`）
依赖后端：MongoDB（本地 Docker）、远程 Milvus（`http://192.168.10.170:19530`）、MinIO、硅基流动 API（LLM/Embedding/Rerank）

## 一、场景一：只读/轻量接口压测（不调用外部 LLM）

- 并发：30 个虚拟用户，每秒 ramp-up 15 个，持续 45 秒
- 任务分布：`/api/health`、`/api/meta`、`/`（前端首页）、`/api/documents`、`/api/documents/{id}`、`/api/documents/{id}/chunks`、`/api/conversations`、`/api/auth/me`（含 Bearer Token 鉴权）

| 接口 | 请求数 | 失败 | 平均(ms) | P50 | P95 | P99 | Max | RPS |
|---|---|---|---|---|---|---|---|---|
| GET /api/health | 361 | 0 | 23.1 | 16 | 63 | 180 | 209 | 8.47 |
| GET /api/documents | 382 | 0 | 23.2 | 17 | 64 | 110 | 190 | 8.96 |
| GET /api/documents/{id}/chunks | 257 | 0 | 33.8 | 26 | 85 | 180 | 218 | 6.03 |
| GET / (前端首页) | 249 | 0 | 12.8 | 7 | 47 | 100 | 119 | 5.84 |
| GET /api/meta | 186 | 0 | 7.3 | 5 | 16 | 41 | 98 | 4.36 |
| GET /api/conversations | 157 | 0 | 22.8 | 15 | 61 | 198 | 198 | 3.68 |
| GET /api/documents/{id} | 156 | 0 | 22.1 | 17 | 52 | 160 | 190 | 3.66 |
| GET /api/auth/me | 149 | 0 | 17.1 | 12 | 41 | 140 | 161 | 3.50 |
| POST /api/auth/login（每用户一次） | 30 | 0 | 258.0 | 250 | 400 | 410 | 410 | 0.70 |
| **合计** | **1927** | **0** | **24.8** | **15** | **71** | **240** | **410** | **45.2** |

结论：只读接口 0 失败，P95 约 71 ms，P99 约 240 ms，吞吐约 45 RPS；唯一较慢的是登录（PBKDF2 20 万次哈希，P50 250 ms，符合预期）。列表类接口（documents/conversations/health）包含 MongoDB / Milvus 连接检查，延迟在 20–35 ms，可接受。

## 二、场景二：混合问答压测（SSE 全链路，含真实 LLM 调用）

- 并发：5 个虚拟用户，每秒 1 个，持续 60 秒
- 任务分布：问答 `POST /api/chat/stream` 权重 100，轻量任务权重 100（随机取 `text.csv` 中的问题）
- 说明：问答单次包含 改写(多轮才触发) → 向量化 → Milvus 混合检索 + HyDE(一次 LLM 调用) → Rerank → LLM 流式生成，耗时受外部模型服务延迟主导

| 接口 | 请求数 | 失败 | 平均(ms) | P50 | P95 | P99 | Max | RPS |
|---|---|---|---|---|---|---|---|---|
| POST /api/chat/stream (SSE) | 20 | 0 | 11721 | 12000 | 14000 | 14000 | 14276 | 0.35 |
| 其他只读接口合计 | 24 | 0 | 4–22 | — | — | — | 22.6 | 0.42 |
| POST /api/auth/login（每用户一次） | 5 | 0 | 200 | 200 | 210 | 210 | 214 | 0.09 |
| **合计** | **49** | **0** | **4810** | **180** | **14000** | **14000** | **14276** | **0.86** |

结论：
- 5 并发下 60 秒完成 20 次完整问答，0 失败；单次问答端到端 P50 约 12 s、P95 约 14 s，主要由外部 LLM（HyDE 生成 + Rerank + 流式回答）耗时决定。
- 服务端日志无 ERROR/Exception；SSE 响应均包含 `done` 事件且无 `error` 事件。
- 期间只读接口仍为毫秒级，未被问答请求阻塞（FastAPI 同步生成器 + 线程池，问答不会卡死服务）。

## 三、产出文件

均位于 `backend/eval/eval_doc/`：

| 文件 | 说明 |
|---|---|
| `locustfile.py` | Locust 压测脚本（`CHAT_WEIGHT`/`LOCUST_USER`/`LOCUST_PASS` 可配） |
| `loadtest_light_report.html` / `loadtest_light_stats.csv` / `loadtest_light_stats_history.csv` / `loadtest_light_failures.csv` / `loadtest_light_exceptions.csv` | 场景一报告与原始数据 |
| `loadtest_chat_report.html` / `loadtest_chat_stats.csv` / `loadtest_chat_stats_history.csv` / `loadtest_chat_failures.csv` / `loadtest_chat_exceptions.csv` | 场景二报告与原始数据 |
| `LOADTEST_REPORT.md` | 本汇总报告 |

## 四、复现命令

```powershell
cd d:\fin-kb

# 先启动后端
.venv\Scripts\python.exe backend\app\main.py

# 场景一：只读接口
$env:CHAT_WEIGHT="0"
.venv\Scripts\python.exe -m locust -f backend\eval\eval_doc\locustfile.py --headless -u 30 -r 15 -t 45s `
  --host http://127.0.0.1:8000 `
  --html backend\eval\eval_doc\loadtest_light_report.html --csv backend\eval\eval_doc\loadtest_light

# 场景二：混合问答（真实 LLM 调用，按账号余额控制规模）
$env:CHAT_WEIGHT="100"
.venv\Scripts\python.exe -m locust -f backend\eval\eval_doc\locustfile.py --headless -u 5 -r 1 -t 60s `
  --host http://127.0.0.1:8000 `
  --html backend\eval\eval_doc\loadtest_chat_report.html --csv backend\eval\eval_doc\loadtest_chat
```

## 五、备注

- 压测账号 `locust_perf` 及其产生的 20 个测试会话已在压测后从 MongoDB 清理（其余用户/文档数据未动）。
- 首次运行场景一时出现过 30 个并发用户同时注册同一账号的 400 噪音（29 次），已将脚本改为「先登录、失败再注册并用锁串行化」，复跑后 0 失败。
- 如需压测更高并发，建议再压一次只读场景（如 -u 100）观察 P99 拐点；问答场景受外部 LLM 限流与账号额度约束，不宜高并发。
