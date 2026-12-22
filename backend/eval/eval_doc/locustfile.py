"""Locust 压测脚本：对金融知识库问答助手（fin-kb）后端做负载测试。

覆盖接口：
  - 轻量/只读接口：/api/health、/api/meta、/api/documents、/api/documents/{id}、
    /api/documents/{id}/chunks、/api/conversations、/api/auth/me、前端首页 /
  - 核心问答接口：POST /api/chat/stream（SSE 全链路：改写 → 检索/HyDE/重排 → 生成）

用法（先启动后端，见 README / start.bat）：
  # 场景一：只读接口压测（不调用外部 LLM，无费用）
  CHAT_WEIGHT=0  locust -f backend/eval/eval_doc/locustfile.py --headless -u 30 -r 15 -t 45s \
      --host http://127.0.0.1:8000 --html .../loadtest_light_report.html --csv .../loadtest_light

  # 场景二：混合问答压测（含真实 LLM 调用）
  CHAT_WEIGHT=100 locust -f backend/eval/eval_doc/locustfile.py --headless -u 5 -r 1 -t 60s \
      --host http://127.0.0.1:8000 --html .../loadtest_chat_report.html --csv .../loadtest_chat

环境变量：
  CHAT_WEIGHT  问答任务权重（默认 0 表示不加问答；轻量任务权重固定 100）
  LOCUST_USER  压测账号（默认 locust_perf；首次自动注册，已存在则登录）
  LOCUST_PASS  压测账号密码（默认 locust_pass_123）
"""
import csv
import os
import random
import threading
from pathlib import Path

from locust import HttpUser, between, events, task

HERE = Path(__file__).resolve().parent
QUESTIONS_CSV = HERE / "text.csv"

CHAT_WEIGHT = int(os.getenv("CHAT_WEIGHT", "0"))
LOCUST_USER = os.getenv("LOCUST_USER", "locust_perf")
LOCUST_PASS = os.getenv("LOCUST_PASS", "locust_pass_123")

_questions = []
if QUESTIONS_CSV.exists():
    with QUESTIONS_CSV.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            q = (row.get("question") or "").strip()
            if q:
                _questions.append(q)
if not _questions:
    _questions = ["公司名称：北京天际数字技术股份公司，2025年营业收入是多少？"]

_login_lock = threading.Lock()


def _login_or_register(client):
    """优先登录压测账号；账号不存在（首次运行）时再注册，返回 token。

    用锁串行化，避免多个虚拟用户同时注册同一账号产生 400 误报。
    """
    with _login_lock:
        r = client.post(
            "/api/auth/login",
            json={"username": LOCUST_USER, "password": LOCUST_PASS},
            name="POST /api/auth/login (once)",
        )
        if r.status_code == 200:
            return r.json()["token"]
        r = client.post(
            "/api/auth/register",
            json={"username": LOCUST_USER, "password": LOCUST_PASS},
            name="POST /api/auth/register (once)",
        )
        if r.status_code == 200:
            return r.json()["token"]
        return ""


class KBUser(HttpUser):
    wait_time = between(0.2, 1.0)

    def on_start(self):
        self.headers = {"Content-Type": "application/json"}
        self.token = _login_or_register(self.client)
        if self.token:
            self.headers = {"Authorization": f"Bearer {self.token}"}
        # 拿一个文档 id 用于详情/块列表接口
        self.doc_id = ""
        self.doc_ids = []
        r = self.client.get("/api/documents", headers=self.headers, name="GET /api/documents")
        if r.status_code == 200:
            try:
                items = r.json().get("items", [])
                self.doc_ids = [it.get("id") for it in items if it.get("id")]
                self.doc_id = self.doc_ids[0] if self.doc_ids else ""
            except Exception:  # noqa: BLE001
                pass

    # ---------- 轻量/只读接口 ----------
    def light_ops(self):
        ops = [
            (self._health, 20),
            (self._meta, 10),
            (self._index, 15),
            (self._documents, 20),
            (self._document_detail, 10),
            (self._document_chunks, 15),
            (self._conversations, 10),
            (self._me, 10),
        ]
        weights = [w for _, w in ops]
        fn = random.choices([f for f, _ in ops], weights=weights, k=1)[0]
        fn()

    def _health(self):
        self.client.get("/api/health", name="GET /api/health")

    def _meta(self):
        self.client.get("/api/meta", name="GET /api/meta")

    def _index(self):
        self.client.get("/", name="GET / (前端首页)")

    def _documents(self):
        self.client.get("/api/documents", headers=self.headers, name="GET /api/documents")

    def _document_detail(self):
        if self.doc_id:
            self.client.get(f"/api/documents/{self.doc_id}", headers=self.headers, name="GET /api/documents/{id}")
        else:
            self.client.get("/api/documents", headers=self.headers, name="GET /api/documents")

    def _document_chunks(self):
        if self.doc_id:
            self.client.get(
                f"/api/documents/{self.doc_id}/chunks?limit=20",
                headers=self.headers,
                name="GET /api/documents/{id}/chunks",
            )
        else:
            self.client.get("/api/documents", headers=self.headers, name="GET /api/documents")

    def _conversations(self):
        self.client.get("/api/conversations", headers=self.headers, name="GET /api/conversations")

    def _me(self):
        self.client.get("/api/auth/me", headers=self.headers, name="GET /api/auth/me")

    # ---------- 核心问答（SSE 全链路，含真实 LLM 调用） ----------
    def chat(self):
        if not self.token:
            return
        question = random.choice(_questions)
        with self.client.post(
            "/api/chat/stream",
            json={"question": question},
            headers=self.headers,
            timeout=180,
            catch_response=True,
            name="POST /api/chat/stream (SSE)",
        ) as resp:
            if resp.status_code != 200:
                resp.failure(f"HTTP {resp.status_code}: {resp.text[:200]}")
            elif "event: done" not in (resp.text or ""):
                resp.failure("SSE 响应缺少 done 事件")
            elif "event: error" in (resp.text or ""):
                resp.failure("SSE 返回 error 事件: " + resp.text[:200])

    tasks = {light_ops: 100}
    if CHAT_WEIGHT > 0:
        tasks[chat] = CHAT_WEIGHT
