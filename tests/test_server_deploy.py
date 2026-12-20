"""用临时工作台核验服务器边界、跨系统归属和登录态清理，全程不调用模型。"""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.backend.main import create_app
from app.backend.storage import V5Store
from app.server import application, origin
from auth_support import PERSONAL, PERSONAL_PASSWORD, bootstrap, login
from deploy.snapshot import pack


class ServerDeploymentTests(unittest.TestCase):
    """所有写入均限制在本次生成的测试目录。"""

    def setUp(self):
        """为每条用例分配独立的账号库和迁移包位置。"""
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "source"
        self.bundle = self.root.parent / "migration.tar.gz"
        self.site = "https://desk.example.org"

    def fixture(self):
        """新建一个未归属的旧版任务，用正常初始化流程绑定账号。"""
        archive = V5Store(self.root / "archives" / "unit" / "runtime")
        tid = archive.create("合成试验", "核实材料", 200)["id"]
        (archive.run_dir(tid) / "materials" / "测试.docx").write_bytes(b"original")
        app = create_app(self.root)
        client = TestClient(app)
        self.addCleanup(client.close)
        self.assertEqual(bootstrap(client)["imported"], 1)
        user = login(client)["user"]["id"]
        return app, user, tid

    def test_archive_migration_preserves_owner_and_excludes_secrets(self):
        """原账号与配额保留，地址键只在副本内替换，不复用浏览器凭证。"""
        app, uid, tid = self.fixture()
        (self.root / "credential.bin").write_bytes(b"not-a-real-secret")
        (self.root / "settings.json").write_text('{"model":"deepseek-flash","api_key":"excluded"}')
        (self.root / "backups").mkdir()
        (self.root / "backups" / "local.sqlite3").touch()
        with app.state.store.connect() as db:
            old = db.execute("SELECT source FROM task_owners WHERE task_id=?", (tid,)).fetchone()[0]
            db.execute("UPDATE accounts SET activation='old',activate_until=9999999999")
        counts = pack(self.root, self.bundle)
        self.assertEqual((counts["accounts"], counts["materials"], counts["archives"]), (2, 1, 1))
        restored = self.root.parent / "copy"
        with tarfile.open(self.bundle) as archive:
            self.assertTrue(all(p.uid == p.gid == 10001 and not p.mode & 0o077 for p in archive))
            archive.extractall(restored, filter="data")
        data = restored / "data"
        self.assertFalse((data / "credential.bin").exists())
        self.assertFalse((data / "backups").exists())
        self.assertEqual(json.loads((data / "settings.json").read_text()), {"model": "deepseek-flash"})
        expected = sha256(b"/data/archives/unit/runtime/tasks-v5.sqlite3").hexdigest()
        with closing(sqlite3.connect(data / "tasks-v5.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT task_id,uid,source FROM task_owners").fetchall(),
                             [(tid, uid, expected)])
            self.assertFalse(db.execute("SELECT 1 FROM sessions").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM accounts WHERE activation IS NOT NULL").fetchone())
            self.assertEqual(db.execute("SELECT uid,amount FROM quota_grants").fetchall(), [(uid, 3000000)])
        with app.state.store.connect() as db:
            self.assertEqual(db.execute("SELECT source FROM task_owners").fetchone(), (old,))
            self.assertTrue(db.execute("SELECT 1 FROM sessions").fetchone())
        with self.assertRaises(ValueError):
            pack(self.root, self.bundle)

    def test_untrusted_or_active_data_cannot_be_published(self):
        """错挂卷、伪造档案来源以及运行中的队列均须在上线之前被拦下。"""
        with self.assertRaises(RuntimeError):
            application(self.root)
        self.assertFalse(self.root.exists())
        app, uid, _ = self.fixture()
        live = app.state.store.create("研究任务", "", 200, owner=uid, budget=5000)
        app.state.store.update(live["id"], status="running")
        with self.assertRaisesRegex(ValueError, "运行中"):
            pack(self.root, self.bundle)
        app.state.store.update(live["id"], status="paused")
        with app.state.store.connect() as db:
            db.execute("UPDATE task_owners SET source='wrong' WHERE source<>'live'")
        with self.assertRaisesRegex(ValueError, "来源"):
            pack(self.root, self.bundle)
        with self.assertRaisesRegex(RuntimeError, "归属"):
            application(self.root)
        self.assertFalse(self.bundle.exists())

    def test_https_subpath_cookie_and_origin(self):
        """模拟代理剥离前缀，校验浏览器实际使用的 Cookie 路径、来源和注销。"""
        desktop = create_app(self.root)
        with TestClient(desktop) as first:
            bootstrap(first)
        with patch.dict(os.environ, YANXU_ORIGIN=self.site):
            server = application(self.root)
        with TestClient(server, base_url="http://desk.example.org") as client:
            self.assertEqual(client.get("/api/workspace").status_code, 401)
            self.assertEqual(client.get("/api/health", headers={"Host": "other.example.org",
                             "X-Forwarded-Host": "desk.example.org"}).status_code, 403)
            self.assertEqual(client.get("/api/health", headers={"Origin": "http://desk.example.org"}).status_code, 403)
            result = client.get("/api/auth/session", headers={"X-Forwarded-Proto": "http"})
            cookie = result.headers["set-cookie"]
            for flag in ("Path=/yanxu/api", "Secure", "HttpOnly", "SameSite=strict"):
                self.assertIn(flag, cookie)
            headers = {"Origin": self.site, "Cookie": cookie.split(";")[0],
                       "X-Yanxu-CSRF": result.json()["csrf"]}
            signed = client.post("/api/auth/login", headers=headers,
                                 json={"name": PERSONAL, "password": PERSONAL_PASSWORD})
            self.assertEqual(signed.status_code, 200)
            headers.update({"Cookie": signed.headers.get_list("set-cookie")[-1].split(";")[0],
                            "X-Yanxu-CSRF": signed.json()["csrf"]})
            self.assertEqual(client.get("/api/workspace", headers=headers).status_code, 200)
            logout = client.post("/api/auth/logout", headers=headers)
            self.assertIn("Path=/yanxu/api", logout.headers["set-cookie"])
            self.assertEqual(client.get("/api/workspace", headers=headers).status_code, 401)

    def test_origin_is_one_fixed_site(self):
        """外网只允许规范 HTTPS 来源，不能带路径、用户信息或通配符。"""
        for address in ("http://site.example", "https://user@site.example", "https://*.example",
                        "https://site.example/path", "https://site.example:9000", "*"):
            with self.subTest(address=address), patch.dict(os.environ, YANXU_ORIGIN=address):
                with self.assertRaises(ValueError):
                    origin()
