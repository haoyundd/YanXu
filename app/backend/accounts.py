"""本机账号、会话及研究归属。所有身份均用不可复用的内部编号关联。"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from argon2.low_level import Type

from .storage import V5Store, now
from .quota import QuotaLedger

# 显式限制单次验证的内存和并行度，避免本机的研究进程被登录请求挤占。
_HASHER = PasswordHasher(time_cost=3, memory_cost=32768, parallelism=1, type=Type.ID)
_DUMMY = _HASHER.hash(secrets.token_urlsafe(32))
SESSION_SECONDS = 8 * 3600
ACTIVATION_SECONDS = 24 * 3600
SETUP_SECONDS = 15 * 60


class AccessError(Exception):
    """只向界面返回允许公开的错误，敏感输入不进入异常文本。"""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def digest(value: str) -> str:
    """只保存高熵随机码的摘要。用户自己设置的密码单独使用 Argon2id。"""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalized(value: str) -> str:
    """统一大小写和全角字符，保留中文用户名。"""
    return unicodedata.normalize("NFKC", value).strip().casefold()


def _name(value: str) -> str:
    """账号名只允许可见的常用字符，以免出现看不见的重名账号。"""
    name = normalized(value)
    if not re.fullmatch(r"[\w.-]{2,40}", name) or not any(c.isalnum() for c in name):
        raise ValueError("账号需为 2 至 40 个字符，可使用中文、字母、数字、点、下划线和短横线")
    return name


def password_hash(value: str, name: str) -> str:
    """允许密码短语及空格，不截断长口令，拒绝明显弱口令。"""
    value = unicodedata.normalize("NFC", value)
    key = value.strip().casefold()
    weak = {"password123456789", "123456789012345", "1234567890123456",
            "qwertyuiopasdfghjkl", "admin1234567890", "passwordpassword"}
    if not 15 <= len(value) <= 256:
        raise ValueError("密码长度应为 15 至 256 个字符，可以使用一句容易记住的话")
    if (len(set(key)) < 5 or key in weak or normalized(key) == name
            or key in "1234567890" * 26 or key in "abcdefghijklmnopqrstuvwxyz" * 10):
        raise ValueError("密码过于简单，请使用更难猜的长口令")
    return _HASHER.hash(value)


def verify_password(encoded: str, value: str) -> bool:
    """对不存在和未激活的账号也执行一次密码校验。"""
    try:
        return _HASHER.verify(encoded or _DUMMY, unicodedata.normalize("NFC", value))
    except (VerificationError, InvalidHashError):
        return False


def backup_before_upgrade(root: Path) -> Path | None:
    """第一次改造旧库前离线备份。SQLite backup 包含已提交的 WAL，备份不可读时阻止升级。"""
    database = root / "tasks-v5.sqlite3"
    if not database.is_file():
        return None
    from contextlib import closing
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='account_meta'").fetchone():
            return None
    from .agent.worker import WorkerFileLock
    # 旧服务仍可写任务时，不允许从另一个端口抢先迁移同一数据目录。
    lock = WorkerFileLock(root / "worker-v5.lock")
    if not lock.acquire():
        raise RuntimeError("旧版仍在使用该数据目录，请先关闭旧版研序再升级")
    try:
        return _backup_databases(root)
    finally:
        lock.release()


def _backup_databases(root: Path) -> Path:
    """持有进程锁时在独立目录保存可重新打开的原库副本。"""
    from contextlib import closing
    target = root / "backups" / ("before-accounts-" + uuid4().hex)
    target.mkdir(parents=True)
    for name in ("tasks-v5.sqlite3", "chat-v2.sqlite3", "graph-checkpoints.sqlite3"):
        source = root / name
        if not source.is_file():
            continue
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src, \
                closing(sqlite3.connect(target / name)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise RuntimeError("数据库备份校验失败，已停止升级")
    return target


@dataclass(frozen=True)
class Identity:
    """会话只代表一种身份，后台任务使用任务所有者，不持有登录凭证。"""
    id: str
    name: str
    role: str


class Accounts:
    """用与任务相同的 SQLite 事务管理身份、归属、用量和停用时的队列操作。"""

    def __init__(self, store: V5Store):
        self.store = store
        self.quota = QuotaLedger(store)
        with store.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS accounts(
                    id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE,
                    role TEXT NOT NULL CHECK(role IN ('admin','researcher')),
                    password TEXT, recovery TEXT, activation TEXT, activate_until INTEGER,
                    enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS account_meta(
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    personal_id TEXT, setup_hash TEXT, setup_until INTEGER);
                INSERT OR IGNORE INTO account_meta(singleton) VALUES(1);
                CREATE TABLE IF NOT EXISTS sessions(
                    token TEXT PRIMARY KEY, uid TEXT NOT NULL, expires INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS sessions_user ON sessions(uid);
                CREATE TABLE IF NOT EXISTS attempts(
                    bucket TEXT PRIMARY KEY, counted INTEGER NOT NULL, until_time INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS task_owners(
                    task_id TEXT PRIMARY KEY, source TEXT NOT NULL, uid TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS owner_tasks ON task_owners(uid,source);
                CREATE TABLE IF NOT EXISTS quota_grants(
                    operation TEXT PRIMARY KEY, uid TEXT NOT NULL, actor TEXT NOT NULL,
                    amount INTEGER NOT NULL CHECK(amount>0), created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS grants_user ON quota_grants(uid);
                CREATE TABLE IF NOT EXISTS quota_requests(
                    request TEXT PRIMARY KEY, uid TEXT NOT NULL, kind TEXT NOT NULL,
                    task_id TEXT NOT NULL, reserved INTEGER NOT NULL, tokens INTEGER,
                    created_at TEXT NOT NULL, settled_at TEXT);
                CREATE INDEX IF NOT EXISTS quota_owner ON quota_requests(uid,kind);
                CREATE INDEX IF NOT EXISTS quota_task ON quota_requests(task_id,kind);
            """)

    def initialized(self) -> bool:
        """仅以已提交的个人账号标记完成初始化，停用账号不会重新开放初始化。"""
        with self.store.connect() as db:
            return db.execute("SELECT personal_id FROM account_meta").fetchone()[0] is not None

    def issue_setup(self) -> str:
        """仅供本机控制台签发首次设置码，网页端没有签发入口。"""
        code = secrets.token_urlsafe(18)
        with self.store.connect() as db:
            if db.execute("UPDATE account_meta SET setup_hash=?,setup_until=? WHERE personal_id IS NULL",
                          (digest(code), int(time.time()) + SETUP_SECONDS)).rowcount != 1:
                raise ValueError("本机已经设置完成")
        return code

    def throttle(self, action: str, subject: str, address: str) -> None:
        """分别约束单账号和单来源的短时尝试。计数独立提交，验证失败时不回滚。"""
        stamp = int(time.time())
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM attempts WHERE until_time<=?", (stamp,))
            for key, limit in ((address, 60), ("name:" + normalized(subject), 10)):
                bucket = digest(action + "|" + key)
                row = db.execute("SELECT counted FROM attempts WHERE bucket=?", (bucket,)).fetchone()
                if row and row[0] >= limit:
                    raise AccessError(429, "操作过于频繁，请稍后再试")
                db.execute("""INSERT INTO attempts VALUES(?,1,?)
                              ON CONFLICT(bucket) DO UPDATE SET counted=counted+1""", (bucket, stamp + 60))

    @staticmethod
    def _insert(db: sqlite3.Connection, name: str, role: str, password: str | None = None) -> tuple[str, str]:
        """签发一个激活码或恢复码。两者互斥，明文仅随本次操作返回。"""
        uid, code = uuid4().hex, secrets.token_urlsafe(24)
        try:
            db.execute("""INSERT INTO accounts
                       (id,name,role,password,recovery,activation,activate_until,created_at)
                       VALUES(?,?,?,?,?,?,?,?)""", (uid, name, role, password,
                       digest(code) if password else None, None if password else digest(code),
                       None if password else int(time.time()) + ACTIVATION_SECONDS, now()))
        except sqlite3.IntegrityError:
            raise ValueError("这个账号名已被使用，请另选一个") from None
        return uid, code

    def setup(self, code: str, admin: str, admin_password: str, personal: str,
              personal_password: str, quota: int, catalog) -> dict:
        """在同一事务里初始化两种身份和历史归属。旧队列留给本人复核后继续。"""
        def check(db):
            row = db.execute("SELECT personal_id,setup_hash,setup_until FROM account_meta").fetchone()
            if row[0] is not None:
                raise AccessError(409, "本机已完成首次设置，请直接登录")
            if not row[1] or row[2] <= time.time() or not hmac.compare_digest(row[1], digest(code)):
                raise AccessError(403, "首次设置码无效或已过期，请在本机重新生成")

        with self.store.connect() as db:
            check(db)
        admin, personal = _name(admin), _name(personal)
        if admin == personal or unicodedata.normalize("NFC", admin_password) == unicodedata.normalize("NFC", personal_password):
            raise ValueError("请分别设置不同的管理员账号、研究账号和密码")
        first, second = password_hash(admin_password, admin), password_hash(personal_password, personal)
        archives = catalog.archive_sources(refresh=True)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            check(db)
            aid, admin_code = self._insert(db, admin, "admin", first)
            uid, personal_code = self._insert(db, personal, "researcher", second)
            current = {tid for (tid,) in db.execute("SELECT id FROM tasks")}
            for tid in current | set(archives):
                source = "live" if tid in current else archives[tid]
                if tid in current and tid in archives:
                    source = "conflict"
                db.execute("INSERT INTO task_owners VALUES(?,?,?)", (tid, source, uid))
            self._pause(db, uid, migrating=True)
            if quota:
                db.execute("INSERT INTO quota_grants VALUES(?,?,?,?,?)", ("initial", uid, aid, quota, now()))
            db.execute("UPDATE account_meta SET personal_id=?,setup_hash=NULL,setup_until=NULL", (uid,))
            return {"admin_recovery": admin_code, "personal_recovery": personal_code,
                    "imported": db.execute("SELECT COUNT(*) FROM task_owners WHERE source<>'conflict'").fetchone()[0]}

    def login(self, name: str, password: str) -> tuple[Identity, str]:
        """验证在写锁外执行，签发会话前再次核对账号状态，防止并发重置后旧密码生效。"""
        with self.store.connect() as db:
            row = db.execute("SELECT id,name,role,password FROM accounts WHERE name=?", (normalized(name),)).fetchone()
        if not verify_password(row[3] if row else "", password) or not row:
            raise AccessError(401, "账号或密码不正确，或账号不可用")
        secret = secrets.token_urlsafe(32)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM accounts WHERE id=? AND password=? AND enabled=1",
                              (row[0], row[3])).fetchone():
                raise AccessError(401, "账号或密码不正确，或账号不可用")
            db.execute("DELETE FROM sessions WHERE expires<=?", (int(time.time()),))
            db.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(secret), row[0], int(time.time()) + SESSION_SECONDS))
            db.execute("DELETE FROM attempts WHERE bucket=?", (digest("login|name:" + row[1]),))
        return Identity(*row[:3]), secret

    def identify(self, secret: str) -> Identity | None:
        """检查访问凭证、有效期和启用状态。注销后已打开的事件流也复用此校验。"""
        if not secret or len(secret) > 128:
            return None
        with self.store.connect() as db:
            row = db.execute("""SELECT a.id,a.name,a.role FROM sessions s JOIN accounts a ON s.uid=a.id
                          WHERE s.token=? AND s.expires>? AND a.enabled=1""", (digest(secret), int(time.time()))).fetchone()
        return Identity(*row) if row else None

    def logout(self, secret: str) -> None:
        """普通退出只撤销这一个会话，不改变任务状态和其他设备的会话。"""
        with self.store.connect() as db:
            db.execute("DELETE FROM sessions WHERE token=?", (digest(secret),))

    def redeem(self, name: str, code: str, password: str, *, activate: bool) -> str:
        """激活和找回使用不同的凭证，并以带条件的更新保证旧码并发提交仅生效一次。"""
        name = normalized(name)
        condition = ("password IS NULL AND activation=? AND activate_until>?" if activate
                     else "password IS NOT NULL AND recovery=?")
        def valid(db):
            params = (name, digest(code)) + ((int(time.time()),) if activate else ())
            row = db.execute("SELECT id FROM accounts WHERE name=? AND enabled=1 AND " + condition, params).fetchone()
            if not row:
                raise AccessError(400, "账号或验证码无效，请检查是否已使用、过期或停用")
            return row[0]
        with self.store.connect() as db:
            valid(db)
        encoded, recovery = password_hash(password, name), secrets.token_urlsafe(24)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            uid = valid(db)
            db.execute("""UPDATE accounts SET password=?,recovery=?,activation=NULL,
                          activate_until=NULL WHERE id=?""", (encoded, digest(recovery), uid))
            db.execute("DELETE FROM sessions WHERE uid=?", (uid,))
            if not activate:
                self._pause(db, uid)
        return recovery

    def change(self, who: Identity, current: str, new: str | None) -> str:
        """换领恢复码必须验证原密码。密码变更同时撤销所有旧登录。"""
        with self.store.connect() as db:
            row = db.execute("SELECT password FROM accounts WHERE id=? AND enabled=1", (who.id,)).fetchone()
        if not row or not verify_password(row[0], current):
            raise AccessError(400, "当前密码不正确")
        encoded = password_hash(new, who.name) if new is not None else row[0]
        recovery = secrets.token_urlsafe(24)
        with self.store.connect() as db:
            if not db.execute("UPDATE accounts SET password=?,recovery=? WHERE id=? AND password=? AND enabled=1",
                              (encoded, digest(recovery), who.id, row[0])).rowcount:
                raise AccessError(409, "账号状态已变化，请重新登录")
            if new is not None:
                db.execute("DELETE FROM sessions WHERE uid=?", (who.id,))
        return recovery

    @staticmethod
    def require_admin(db: sqlite3.Connection, actor: Identity) -> None:
        """变更账号和额度时，在事务内再次确认管理员没有失效。"""
        if not db.execute("SELECT 1 FROM accounts WHERE id=? AND role='admin' AND enabled=1",
                          (actor.id,)).fetchone():
            raise AccessError(403, "需要管理员权限")

    def invite(self, actor: Identity, name: str) -> dict:
        """管理员只能分配研究账号，不能通过重发激活码接管已启用的账号。"""
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.require_admin(db, actor)
            uid, code = self._insert(db, _name(name), "researcher")
        return {"id": uid, "activation": code, "valid_hours": ACTIVATION_SECONDS // 3600}

    def reissue(self, actor: Identity, uid: str) -> dict:
        """仅换发尚未激活的有效账号的激活码。"""
        code = secrets.token_urlsafe(24)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.require_admin(db, actor)
            if not db.execute("""UPDATE accounts SET activation=?,activate_until=? WHERE id=?
                    AND role='researcher' AND password IS NULL AND enabled=1""",
                    (digest(code), int(time.time()) + ACTIVATION_SECONDS, uid)).rowcount:
                raise ValueError("只能给待激活的研究账号换发激活码")
        return {"id": uid, "activation": code, "valid_hours": ACTIVATION_SECONDS // 3600}

    def enable(self, actor: Identity, uid: str, enabled: bool) -> None:
        """停用、撤销会话和暂停队列一起提交。启用绝不自动入队。"""
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.require_admin(db, actor)
            if not db.execute("UPDATE accounts SET enabled=? WHERE id=? AND role='researcher'",
                              (int(enabled), uid)).rowcount:
                raise KeyError("账号不存在")
            if not enabled:
                db.execute("DELETE FROM sessions WHERE uid=?", (uid,))
                self._pause(db, uid)

    def _pause(self, db: sqlite3.Connection, uid: str, migrating: bool = False) -> None:
        """旧进程已停止时直接暂停；运行中的调用在下一处安全边界停止。"""
        rows = db.execute("""SELECT DISTINCT w.task_id FROM worker_runs w JOIN task_owners o
            ON o.task_id=w.task_id WHERE o.uid=? AND w.status IN ('queued','running','pausing','cancelling')""",
            (uid,)).fetchall()
        for (tid,) in rows:
            task = self.store._get_task(db, tid)
            if task["status"] == "cancelling":
                if migrating:
                    self.store._transition(db, task, "cancelled", "cancelled", "已确认迁移前的取消请求")
            elif task["status"] in {"queued", "running", "pausing"}:
                status = "paused" if migrating or task["status"] == "queued" else "pausing"
                self.store._transition(db, task, status, status, "账号状态已变化，请登录后手动继续")

    def replace_admin(self, name: str, password: str) -> str:
        """限本机交互式维护命令补建管理员，旧管理员会话失效，任何研究不改归属。"""
        if not self.initialized():
            raise ValueError("请先完成首次设置")
        name = _name(name)
        encoded = password_hash(password, name)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM sessions WHERE uid IN (SELECT id FROM accounts WHERE role='admin')")
            db.execute("UPDATE accounts SET enabled=0 WHERE role='admin'")
            _, recovery = self._insert(db, name, "admin", encoded)
        return recovery

    def owned(self, who: Identity) -> dict[str, str]:
        """仅返回当前账号可见的任务编号和登记来源，列表和单个入口采用相同规则。"""
        with self.store.connect() as db:
            return dict(db.execute("SELECT task_id,source FROM task_owners WHERE uid=? AND source<>'conflict'", (who.id,)))

    def source(self, who: Identity, tid: str) -> str | None:
        """详情请求只查询当前一条归属，不遍历全部项目。"""
        with self.store.connect() as db:
            row = db.execute("SELECT source FROM task_owners WHERE uid=? AND task_id=? AND source<>'conflict'",
                             (who.id, tid)).fetchone()
        return row[0] if row else None
