"""新版多用户工作台回归。用真实 HTTP 路由、独立 Cookie 和临时 SQLite，禁止模型联网。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
from secrets import token_urlsafe
import sqlite3
import tempfile
from threading import Barrier
import time
import unittest
from uuid import uuid4

from docx import Document
from fastapi.testclient import TestClient

from app.backend.accounts import AccessError, SESSION_SECONDS, backup_before_upgrade
from app.backend.agent.worker import WorkerFileLock
from app.backend.main import create_app
from app.backend.quota import QuotaStop
from app.backend.storage import V5Store
from auth_support import ADMIN, ADMIN_PASSWORD, PERSONAL, PERSONAL_PASSWORD, bootstrap, login, session

SECOND_PASSWORD = token_urlsafe(26)


def no_model(*args, **kwargs):
    """包括意外启动的任务也不得使用真实模型。"""
    raise AssertionError("本用例不允许执行模型调用")


def create(client, title="研究甲的私人记录", budget=None):
    """通过上传接口真实解析合成 Word 材料。"""
    doc = Document()
    doc.add_paragraph("仪器于室内复核，平均测量距离为 12 米。")
    binary = BytesIO()
    doc.save(binary)
    fields = {"title": title, "min_chars": "300"}
    if budget is not None:
        fields["max_tokens"] = str(budget)
    return client.post("/api/tasks", data=fields, files={"files": ("记录甲.docx", binary.getvalue())})


class AccountTests(unittest.TestCase):
    """无需后台消费者的用例直接控制队列，从而精确模拟停用和迟到回执。"""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.app = create_app(self.root, model_factory=no_model, chat_model_factory=no_model)
        self.accounts = self.app.state.accounts
        self.store = self.app.state.store
        self.ledger = self.accounts.quota
        self.a, self.admin, self.b = [TestClient(self.app) for _ in range(3)]
        for client in (self.a, self.admin, self.b):
            self.addCleanup(client.close)
        self.codes = bootstrap(self.a)
        self.uid = login(self.a)["user"]["id"]
        login(self.admin, ADMIN, ADMIN_PASSWORD)

    def add_user(self):
        """新用户仅获得限时激活码，管理员不参与密码设置。"""
        invite = self.admin.post("/api/admin/users", json={"name": "第二位研究者"}).raise_for_status().json()
        session(self.b)
        data = {"name": "第二位研究者", "code": invite["activation"], "password": SECOND_PASSWORD}
        response = self.b.post("/api/auth/activate", json=data).raise_for_status().json()
        self.assertTrue(response["recovery"])
        self.assertEqual(self.b.post("/api/auth/activate", json=data).status_code, 400)
        login(self.b, data["name"], SECOND_PASSWORD)
        return invite["id"]

    def test_credentials_and_cookie_boundary(self):
        """检查匿名、跨来源、缺令牌、配置越权、过期和旧 Cookie 重放。"""
        self.assertEqual(self.b.get("/api/tasks").status_code, 401)
        self.assertEqual(self.b.get("/api/workspace").status_code, 401)
        self.assertEqual(self.b.get("/api/settings").status_code, 401)
        self.assertEqual(self.b.get("/api/health").json()["auth_version"], 1)
        self.assertEqual(self.a.get("/api/admin/users").status_code, 403)
        self.assertEqual(self.a.put("/api/settings", json={}).status_code, 403)
        self.assertEqual(self.admin.post("/api/settings/test").status_code, 403)
        self.assertEqual(self.a.post("/api/tasks", headers={"X-Yanxu-CSRF": ""}).status_code, 403)
        self.assertEqual(self.a.get("/api/tasks", headers={"origin": "https://example.invalid"}).status_code, 403)
        self.assertEqual(self.a.post("/api/auth/setup", json={}).status_code, 422)
        self.assertRaises(ValueError, self.accounts.issue_setup)
        session(self.b)
        bad = self.b.post("/api/auth/login", json={"name": PERSONAL, "password": [], "role": "admin"})
        self.assertEqual(bad.status_code, 422)
        response = self.b.post("/api/auth/login", json={"name": PERSONAL, "password": PERSONAL_PASSWORD})
        self.assertEqual(response.status_code, 200)
        header = response.headers["set-cookie"].lower()
        self.assertIn("httponly", header)
        self.assertIn("samesite=strict", header)
        old = dict(self.a.cookies)
        self.a.post("/api/auth/logout").raise_for_status()
        self.a.cookies.update(old)
        self.assertEqual(self.a.get("/api/tasks").status_code, 401)
        self.assertEqual(self.b.get("/api/tasks").status_code, 200)
        with self.store.connect() as db:
            db.execute("UPDATE sessions SET expires=expires-?", (SESSION_SECONDS + 1,))
        self.assertEqual(self.b.get("/api/tasks").status_code, 401)
        records = self.store.database.read_bytes()
        for value in (PERSONAL_PASSWORD, ADMIN_PASSWORD, *old.values(), self.codes["personal_recovery"]):
            self.assertNotIn(value.encode(), records)
        self.assertIn(b"$argon2id$", records)

    def test_wrong_login_limited_and_no_account_disclosure(self):
        """同名连续失败受到限制，不影响其他正常用户。"""
        session(self.b)
        def wrong(name):
            return self.b.post("/api/auth/login", json={"name": name, "password": "incorrect"})
        self.assertEqual(wrong("missing").json(), wrong(PERSONAL).json())
        for _ in range(9):
            self.assertEqual(wrong(PERSONAL).status_code, 401)
        self.assertEqual(wrong(PERSONAL).status_code, 429)
        self.assertEqual(self.admin.get("/api/admin/users").status_code, 200)

    def test_activation_expiry_and_reissue(self):
        """过期、换发和激活后的旧码都不能获得新会话。"""
        info = self.admin.post("/api/admin/users", json={"name": "用户乙"}).json()
        uid = info["id"]
        with self.store.connect() as db:
            db.execute("UPDATE accounts SET activate_until=0 WHERE id=?", (uid,))
        session(self.b)
        payload = {"name": "用户乙", "code": info["activation"], "password": SECOND_PASSWORD}
        self.assertEqual(self.b.post("/api/auth/activate", json=payload).status_code, 400)
        path = "/api/admin/users/" + uid + "/activation"
        code = self.admin.post(path).json()["activation"]
        self.assertEqual(self.b.post("/api/auth/activate", json=payload).status_code, 400)
        payload["code"] = code
        self.assertEqual(self.b.post("/api/auth/activate", json={**payload, "password": "a" * 14}).status_code, 422)
        payload["password"] = "这是一次单独的新账号口令测试 你好"
        self.b.post("/api/auth/activate", json=payload).raise_for_status()
        self.assertEqual(self.admin.post(path).status_code, 422)
        self.assertEqual(self.admin.post("/api/admin/users", json={"name": "用户乙"}).status_code, 422)

    def test_own_resources_only(self):
        """覆盖两个任务 API、聊天、原件、图、版面、Trace，以及所有可能修改研究的入口。"""
        uid = self.add_user()
        tid = create(self.a).raise_for_status().json()["id"]
        workspace, task = "/api/workspace/" + tid, "/api/tasks/" + tid
        source = self.app.state.bridge.corpus(tid)["sources"][0]
        sid = source["source_id"]
        self.a.get(workspace + "/source/" + sid).raise_for_status()
        cid = self.a.post(task + "/conversations").json()["id"]
        self.assertEqual(self.b.get("/api/workspace").json()["tasks"], [])
        self.assertEqual(self.b.get("/api/tasks").json()["tasks"], [])
        self.assertEqual(create(self.b).status_code, 422)
        self.assertEqual(self.admin.get("/api/workspace").status_code, 403)
        meta = self.admin.get("/api/admin/users").json()
        self.assertNotIn(tid, str(meta))
        self.assertNotIn("研究甲的私人记录", str(meta))
        self.assertNotIn("记录甲.docx", str(meta))
        self.assertEqual(set(row["id"] for row in meta["users"]), {self.uid, uid})
        original = self.store.get(tid)
        for other in (self.b, self.admin):
            for path in (workspace, workspace + "/report", workspace + "/audit", workspace + "/graph",
                         workspace + "/drafts", workspace + "/source/" + sid, workspace + "/materials/" + sid,
                         workspace + "/evidence/unknown", workspace + "/download", workspace + "/trace",
                         workspace + "/trace/usage", workspace + "/trace/export", task, task + "/source/" + sid,
                         task + "/events", task + "/trace", task + "/trace/export", task + "/trace/usage",
                         task + "/download", task + "/layout/1", task + "/history/1", task + "/conversations",
                         task + "/conversations/" + cid + "/messages"):
                self.assertEqual(other.get(path).status_code, 404, path)
            for action in ("pause", "resume", "retry", "cancel", "start", "revise", "layout/confirm",
                           "layout/render", "export", "chat/stream", "conversations", "chat/none/stop", "chat/none/dismiss"):
                self.assertEqual(other.post(task + "/" + action, json={}).status_code, 404, action)
            self.assertEqual(other.delete(task + "/conversations/" + cid).status_code, 404)
            self.assertEqual(other.put(task + "/budget", json={"max_tokens": 100}).status_code, 404)
            self.assertEqual(other.put(workspace + "/goal", json={}).status_code, 404)
        self.assertEqual(self.store.get(tid), original)
        self.assertEqual(len(self.a.get(task + "/conversations").json()["conversations"]), 1)
        self.assertEqual(session(self.a)["quota"]["available"], 3_000_000)

    def test_trace_export_pages_are_session_bound(self):
        """逐页导出需要保持会话。其他账号、旧会话均不得使用已保存的下载链接。"""
        tid = create(self.a).raise_for_status().json()["id"]
        for _ in range(109):
            self.store.event(tid, "test", "导出分页测试")
        events = self.store.events(tid, after=0, limit=500)
        self.assertGreater(len(events), 100)
        urls = [f"/api/{area}/{tid}/trace/export" for area in ("workspace", "tasks")]
        for url in urls:
            result = self.a.get(url).raise_for_status()
            self.assertIn("no-store", result.headers["cache-control"])
            self.assertEqual([json.loads(line) for line in result.iter_lines()], events)
        self.a.post("/api/auth/logout").raise_for_status()
        for url in urls:
            self.assertEqual(self.a.get(url).status_code, 401)
            self.assertEqual(self.admin.get(url).status_code, 404)

    def test_low_balance_default_and_no_deductions_for_reading(self):
        """小额用户只按余额设置上限，错误输入不留半成品，余额为零仍可回查已上传材料。"""
        uid = self.add_user()
        path = f"/api/admin/users/{uid}/grants"
        self.admin.post(path, json={"operation": uuid4().hex, "amount": 1_000}).raise_for_status()
        for budget in [0, -1, 1001]:
            self.assertEqual(create(self.b, budget=budget).status_code, 422)
        self.assertEqual(self.b.get("/api/tasks").json()["tasks"], [])
        tid = create(self.b).raise_for_status().json()["id"]
        self.assertEqual(self.store.get(tid)["run_settings"]["max_tokens"], 1_000)
        self.assertEqual(session(self.b)["quota"]["available"], 1_000)
        rid = uuid4().hex
        self.ledger.reserve(tid, rid, "chat", 1_000)
        self.ledger.settle(rid, 1_000)
        self.assertEqual(session(self.b)["quota"]["available"], 0)
        self.assertEqual(self.b.post(f"/api/tasks/{tid}/start").status_code, 422)
        sid = self.app.state.bridge.corpus(tid)["sources"][0]["source_id"]
        page = self.b.get(f"/api/workspace/{tid}/materials/{sid}").raise_for_status().json()
        self.assertIn("12 米", page["blocks"][0]["text"])
        self.assertEqual(session(self.b)["quota"]["available"], 0)
        self.assertEqual(self.store.get(tid)["status"], "ready")

    def test_change_and_concurrent_recovery(self):
        """新恢复码代替旧码，两个窗口同时使用同一恢复码只有一个成功。"""
        fresh = self.a.post("/api/auth/password", json={"current": PERSONAL_PASSWORD}).json()["recovery"]
        reset = {"name": PERSONAL, "code": self.codes["personal_recovery"], "password": SECOND_PASSWORD}
        session(self.b)
        self.assertEqual(self.b.post("/api/auth/recover", json=reset).status_code, 400)
        barrier = Barrier(2)
        def recover(_):
            barrier.wait(timeout=10)
            try:
                return self.accounts.redeem(PERSONAL, fresh, SECOND_PASSWORD, activate=False)
            except AccessError:
                return None
        with ThreadPoolExecutor(2) as workers:
            successes = list(workers.map(recover, range(2)))
        self.assertEqual(sum(bool(result) for result in successes), 1)
        self.assertEqual(self.a.get("/api/tasks").status_code, 401)
        self.assertEqual(login(self.a, PERSONAL, SECOND_PASSWORD)["user"]["id"], self.uid)
        new = self.a.post("/api/auth/password", json={"current": SECOND_PASSWORD, "new": PERSONAL_PASSWORD})
        self.assertTrue(new.json()["login_required"])
        self.assertEqual(self.a.get("/api/tasks").status_code, 401)
        self.assertEqual(login(self.a)["quota"]["available"], 3_000_000)

    def test_admin_replacement_never_inherits_research(self):
        """维护命令只替换管理员身份，历史绑定、用量和个人会话保持不变。"""
        tid = create(self.a).json()["id"]
        self.accounts.replace_admin("替补管理员", SECOND_PASSWORD)
        self.assertEqual(self.admin.get("/api/admin/users").status_code, 401)
        login(self.admin, "替补管理员", SECOND_PASSWORD)
        self.assertEqual(self.admin.get("/api/tasks/" + tid).status_code, 404)
        self.assertEqual(self.a.get("/api/tasks/" + tid).status_code, 200)
        uid = self.add_user()
        self.assertNotEqual(uid, self.uid)
        self.assertEqual(session(self.b)["quota"]["available"], 0)
        self.assertEqual(self.b.get("/api/tasks/" + tid).status_code, 404)

    def test_disable_while_running_and_reenable_is_manual(self):
        """普通退出不打断研究。停用原子撤销会话、暂停排队任务，迟到回执只结算一次。"""
        tid = create(self.a).json()["id"]
        other = create(self.a, "同账号队列中的任务").json()["id"]
        running = self.store.enqueue(tid)
        self.store.claim()
        self.store.enqueue(other)
        request = uuid4().hex
        self.ledger.reserve(tid, request, "research", 800)
        self.a.post("/api/auth/logout").raise_for_status()
        self.assertEqual(self.store.get(tid)["status"], "running")
        login(self.a)
        login(self.b)
        route = f"/api/admin/users/{self.uid}/status"
        self.admin.put(route, json={"enabled": False}).raise_for_status()
        self.assertEqual(self.store.get(other)["status"], "paused")
        self.assertEqual(self.store.get(tid)["status"], "pausing")
        for client in (self.a, self.b):
            self.assertEqual(client.get("/api/tasks").status_code, 401)
        self.assertRaises(QuotaStop, self.ledger.reserve, tid, uuid4().hex, "chat", 5)
        self.assertTrue(self.ledger.settle(request, 300))
        self.assertFalse(self.ledger.settle(request, 600))
        self.store.finish(tid, running["run_id"], "completed")
        self.assertEqual(self.store.get(tid)["status"], "paused")
        session(self.a)
        attempt = {"name": PERSONAL, "code": self.codes["personal_recovery"], "password": SECOND_PASSWORD}
        self.assertEqual(self.a.post("/api/auth/recover", json=attempt).status_code, 400)
        self.admin.put(route, json={"enabled": True}).raise_for_status()
        self.assertEqual(login(self.a)["quota"]["research"], 300)
        self.assertIsNone(self.store.claim())
        self.a.post("/api/tasks/" + tid + "/resume").raise_for_status()
        self.assertEqual(self.store.claim()["run_id"], running["run_id"])

    def test_simultaneous_reserve_and_grant_idempotence(self):
        """两个真实线程争用余额，只能有一个预留成功。不同操作的同额追加分别到账。"""
        tid = create(self.a).json()["id"]
        self.store.enqueue(tid)
        self.store.claim()
        barrier = Barrier(2)
        def reserve(kind):
            rid = uuid4().hex
            barrier.wait(timeout=10)
            try:
                self.ledger.reserve(tid, rid, kind, 2_100_000)
                return rid
            except QuotaStop:
                return None
        with ThreadPoolExecutor(2) as workers:
            wins = [request for request in workers.map(reserve, ("research", "chat")) if request]
        self.assertEqual(len(wins), 1)
        self.assertEqual(session(self.a)["quota"]["available"], 900_000)
        self.ledger.settle(wins[0], 1_200_000)
        path = f"/api/admin/users/{self.uid}/grants"
        grant = {"operation": uuid4().hex, "amount": 500}
        self.assertFalse(self.admin.post(path, json=grant).json()["duplicate"])
        self.assertTrue(self.admin.post(path, json=grant).json()["duplicate"])
        self.assertEqual(self.admin.post(path, json={**grant, "amount": 10}).status_code, 422)
        self.admin.post(path, json={**grant, "operation": uuid4().hex}).raise_for_status()
        self.assertEqual(session(self.a)["quota"]["available"], 1_801_000)
        uid = self.add_user()
        self.assertEqual(self.admin.post(f"/api/admin/users/{uid}/grants", json=grant).status_code, 422)
        self.assertEqual(session(self.b)["quota"]["available"], 0)

    def test_shared_balance_manual_resume_after_topup(self):
        """在计划的 300 万样例中，助手只消耗个人余额，手动续跑沿用原检查点和预算。"""
        self.assertEqual(create(self.a, budget=0).status_code, 422)
        self.assertEqual(create(self.a, budget=3_000_001).status_code, 422)
        self.assertFalse(self.store.list_tasks())
        tid = create(self.a).json()["id"]
        run = self.store.enqueue(tid)
        self.store.claim()
        self.ledger.reserve(tid, "first", "research", 2_800_000)
        self.ledger.settle("first", 2_800_000)
        self.ledger.reserve(tid, "second", "chat", 150_000)
        self.ledger.settle("second", 150_000)
        with self.assertRaises(QuotaStop) as stopped:
            self.ledger.reserve(tid, "third", "research", 80_000)
        self.assertEqual(stopped.exception.kind, "personal")
        self.store.finish(tid, run["run_id"], "paused", required_tokens=80_000, error_type="quota_personal")
        route = f"/api/tasks/{tid}"
        self.assertEqual(self.a.post(route + "/resume").status_code, 422)
        self.admin.post(f"/api/admin/users/{self.uid}/grants",
                        json={"amount": 100_000, "operation": uuid4().hex}).raise_for_status()
        restarted = create_app(self.root, model_factory=no_model)
        with TestClient(restarted) as next_client:
            login(next_client)
            self.assertEqual(next_client.get("/api/workspace/" + tid).json()["task"]["status"], "paused")
            self.assertIsNone(self.store.claim())
        self.a.post(route + "/resume").raise_for_status()
        self.assertEqual(self.a.post(route + "/resume").status_code, 422)
        resumed = self.store.claim()
        self.assertEqual(resumed["run_id"], run["run_id"])
        self.assertEqual(resumed["thread_id"], run["thread_id"])
        self.ledger.reserve(tid, "third", "research", 80_000)
        self.ledger.settle("third", 60_000)
        self.assertEqual(session(self.a)["quota"]["available"], 90_000)
        latest = self.store.get(tid)
        self.assertEqual(latest["run_settings"]["max_tokens"] - latest["usage"]["tokens"], 140_000)
        self.assertEqual(self.a.put(route + "/budget", json={"max_tokens": 2_900_000}).status_code, 422)
        self.store.finish(tid, run["run_id"], "paused")
        self.a.put(route + "/budget", json={"max_tokens": 2_900_000}).raise_for_status()
        self.assertEqual(self.store.get(tid)["status"], "paused")

    def test_missing_receipt_after_crash(self):
        """服务中断后未知用量继续占用预留，原任务不会被自动重新调用。"""
        tid = create(self.a).json()["id"]
        self.store.enqueue(tid)
        self.store.claim()
        self.ledger.reserve(tid, "unfinished", "research", 1500)
        with TestClient(create_app(self.root, model_factory=no_model)) as restored:
            self.assertEqual(login(restored)["quota"]["reserved"], 1500)
            self.assertEqual(self.store.get(tid)["status"], "paused")
            self.assertTrue(self.ledger.settle("unfinished", 750))
            self.assertFalse(self.ledger.settle("unfinished", 750))
            self.assertEqual(session(restored)["quota"]["available"], 2_999_250)


class MigrationTests(unittest.TestCase):
    """以非空旧版本任务、队列及数据库冷启动验证历史迁移。"""

    def test_first_setup_only_once_and_recoverable(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old = V5Store(root)
            tid = old.create("旧版报告", "原有要求", 500)["id"]
            old.update(tid, usage={"calls": 3, "tokens": 600})
            run = old.enqueue(tid)
            old.claim()
            lock = WorkerFileLock(root / "worker-v5.lock")
            self.assertTrue(lock.acquire())
            try:
                self.assertRaises(RuntimeError, backup_before_upgrade, root)
            finally:
                lock.release()
            app = create_app(root, model_factory=no_model)
            backups = list((root / "backups").glob("*/tasks-v5.sqlite3"))
            self.assertEqual(len(backups), 1)
            with closing(sqlite3.connect(backups[0])) as db:
                original = json.loads(db.execute("SELECT data FROM tasks WHERE id=?", (tid,)).fetchone()[0])
                self.assertEqual(original["status"], "running")
            with TestClient(app) as client:
                self.assertEqual(client.get("/api/tasks").status_code, 401)
                time.sleep(.35)
                self.assertEqual(old.get(tid)["attempt"], 1)
                self.assertEqual(old.get(tid)["status"], "running")
                code = app.state.accounts.issue_setup()
                barrier = Barrier(2)
                def setup(_):
                    barrier.wait(timeout=10)
                    try:
                        return app.state.accounts.setup(code, ADMIN, ADMIN_PASSWORD, PERSONAL,
                                                        PERSONAL_PASSWORD, 1000, app.state.workspace.catalog)
                    except AccessError:
                        return None
                with ThreadPoolExecutor(2) as workers:
                    results = list(workers.map(setup, range(2)))
                self.assertEqual(sum(bool(r) for r in results), 1)
                self.assertEqual(login(client)["quota"]["available"], 1000)
                self.assertEqual(old.get(tid)["status"], "paused")
            for _ in range(2):
                with TestClient(create_app(root, model_factory=no_model)) as client:
                    self.assertEqual(login(client)["quota"]["available"], 1000)
                    tasks = client.get("/api/tasks").json()["tasks"]
                    self.assertEqual(len(tasks), 1)
                    self.assertEqual(tasks[0]["run_id"], run["run_id"])
                    self.assertEqual(tasks[0]["usage"]["tokens"], 600)
                    self.assertEqual(tasks[0]["status"], "paused")
            self.assertEqual(len(list((root / "backups").glob("*"))), 1)

    def test_other_user_database_and_late_archive_are_not_imported(self):
        """已启用登录的其他工作台和首次设置后发现的档案均不可自动认领。"""
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as foreign:
            with TestClient(create_app(foreign, model_factory=no_model)) as source:
                bootstrap(source)
                login(source)
                tid = create(source).json()["id"]
            late = Path(root) / "late"
            with TestClient(create_app(root, archive_roots=[foreign, late], model_factory=no_model)) as client:
                bootstrap(client)
                login(client)
                late_id = V5Store(late).create("稍后出现的档案", "", 500)["id"]
                self.assertEqual(client.get("/api/workspace?refresh=true").json()["tasks"], [])
                for key in (tid, late_id):
                    self.assertEqual(client.get("/api/workspace/" + key).status_code, 404)
