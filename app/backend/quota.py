"""用户累计额度。研究与助手共用同一个账本，在任务库内串行预留和结算。"""
from __future__ import annotations

import sqlite3

from .storage import DEFAULTS, now


class QuotaStop(ValueError):
    """向执行器区分个人余额、任务预算与账号状态，暂停时不重置原有进度。"""

    def __init__(self, kind: str, message: str, required: int = 0):
        super().__init__(message)
        self.kind, self.required = kind, required


def balance(db: sqlite3.Connection, uid: str) -> dict:
    """余额只按新账本计算。旧任务附带的累计用量已发生，不再收费。"""
    row = db.execute("""SELECT (SELECT COALESCE(SUM(amount),0) FROM quota_grants WHERE uid=?),
        COALESCE(SUM(CASE WHEN kind='research' THEN tokens END),0),
        COALESCE(SUM(CASE WHEN kind='chat' THEN tokens END),0),
        COALESCE(SUM(reserved),0),COUNT(*)-COUNT(tokens)
        FROM quota_requests WHERE uid=?""", (uid, uid)).fetchone()
    total, research, chat, held, pending = row
    return {"allocated": total, "research": research, "chat": chat, "reserved": held,
            "pending": pending, "available": max(0, total - research - chat - held)}


def active_owner(db: sqlite3.Connection, tid: str) -> str:
    """只为已启用、已确权的实时任务开放模型调用。只读档案不得发起调用。"""
    row = db.execute("""SELECT a.id FROM accounts a JOIN task_owners o ON a.id=o.uid
             WHERE o.task_id=? AND o.source='live' AND a.role='researcher' AND a.enabled=1""",
                     (tid,)).fetchone()
    if not row:
        raise QuotaStop("account", "账号已停用或任务归属未确认")
    return row[0]


class QuotaLedger:
    """每次调用都有唯一编号。请求预留和研究累计值由同一笔事务持久化。"""

    def __init__(self, store):
        self.store = store

    def snapshot(self, uid: str) -> dict:
        """个人中心只显示按用途汇总的数字。"""
        with self.store.connect() as db:
            return balance(db, uid)

    def members(self) -> list[dict]:
        """管理页限研究账号和用量白名单，查询无需读取任务表或任何研究内容。"""
        with self.store.connect() as db:
            db.execute("BEGIN")
            return [{"id": uid, "name": name, "enabled": bool(enabled), "activated": bool(activated),
                     "created_at": created, "quota": balance(db, uid)}
                    for uid, name, enabled, activated, created in db.execute(
                        """SELECT id,name,enabled,password IS NOT NULL,created_at
                        FROM accounts WHERE role='researcher' ORDER BY created_at DESC""")]

    def grant(self, actor, uid: str, amount: int, operation: str) -> dict:
        """重试沿用操作编号。相同编号但不同目标或金额属于冲突，整笔拒绝。"""
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.store.accounts.require_admin(db, actor)
            if not db.execute("SELECT 1 FROM accounts WHERE id=? AND role='researcher'", (uid,)).fetchone():
                raise KeyError("账号不存在")
            prior = db.execute("SELECT uid,actor,amount FROM quota_grants WHERE operation=?", (operation,)).fetchone()
            if prior and prior != (uid, actor.id, amount):
                raise ValueError("追加记录与原操作不一致，请刷新后确认")
            if not prior:
                if type(amount) is not int or not 1 <= amount <= 10_000_000_000:
                    raise ValueError("追加数额必须为有效正整数")
                db.execute("INSERT INTO quota_grants VALUES(?,?,?,?,?)", (operation, uid, actor.id, amount, now()))
            return {"duplicate": bool(prior), "quota": balance(db, uid)}

    @staticmethod
    def register(db, tid, uid, limit: int | None) -> int:
        """创建只记录任务上限，不冻结整项预算。账号必须由已验证的会话提供。"""
        if not db.execute("SELECT 1 FROM accounts WHERE id=? AND role='researcher' AND enabled=1",
                          (uid,)).fetchone():
            raise ValueError("请使用有效的研究账号")
        available = balance(db, uid)["available"]
        if not available:
            raise ValueError("个人额度不足，请联系管理员追加后再新建研究")
        if limit is None:
            limit = min(available, DEFAULTS["max_tokens"])
        if type(limit) is not int or not 1 <= limit <= available:
            raise ValueError("单项预算应为正整数，且不能超过个人可用余额")
        db.execute("INSERT INTO task_owners VALUES(?, 'live', ?)", (tid, uid))
        return limit

    def adjust(self, tid: str, uid: str, amount: int) -> dict:
        """修改总上限时，已经使用和预留的数量不能清零，也不能反向挤占其他任务。"""
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            task = self.store._get_task(db, tid)
            if active_owner(db, tid) != uid:
                raise KeyError("任务不存在")
            if task["status"] in {"queued", "running", "pausing", "cancelling"}:
                raise ValueError("请先暂停研究再调整预算")
            usage = task["usage"]
            spent = usage["tokens"] + usage.get("reserved_tokens", 0)
            if not spent < amount <= spent + balance(db, uid)["available"]:
                raise ValueError("总上限应大于已用和预留之和，新增可用部分不得超过个人余额")
            task["run_settings"] = {**DEFAULTS, **(task.get("run_settings") or {}), "max_tokens": amount}
            task["updated_at"] = now()
            self.store._save_task(db, task)
            self.store._task_event(db, task, "budget", "已更新单项研究预算", {"max_tokens": amount})
            return {"max_tokens": amount}

    def reserve(self, tid: str, request: str, kind: str, amount: int, *, duration: float = 0) -> None:
        """调用前短事务锁定余额，使用数据库最新值，避免多个任务或专家同时超支。"""
        if kind not in {"research", "chat"} or not request or type(amount) is not int or amount <= 0:
            raise ValueError("用量预留参数无效")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            uid = active_owner(db, tid)
            if db.execute("SELECT 1 FROM quota_requests WHERE request=?", (request,)).fetchone():
                raise QuotaStop("duplicate", "此请求已登记，请核对已有用量")
            if kind == "research":
                task = self.store._get_task(db, tid)
                if task["status"] != "running":
                    raise QuotaStop("control", "研究已暂停或停止")
                usage = task["usage"]
                settings = task.get("run_settings") or DEFAULTS
                limit = settings.get("max_tokens")
                if usage["calls"] >= settings["max_calls"]:
                    raise QuotaStop("calls", "模型调用次数已用完")
                if limit is not None and usage["tokens"] + usage.get("reserved_tokens", 0) + amount > limit:
                    raise QuotaStop("task", "单项预算不足以覆盖下一次调用，请调整本项预算", amount)
                usage.update(calls=usage["calls"] + 1, reserved_tokens=usage.get("reserved_tokens", 0) + amount)
                task.update(active_seconds=duration, updated_at=now())
                self.store._save_task(db, task)
            if balance(db, uid)["available"] < amount:
                raise QuotaStop("personal", "个人额度不足，请联系管理员追加额度", amount)
            db.execute("INSERT INTO quota_requests VALUES(?,?,?,?,?,NULL,?,NULL)",
                       (request, uid, kind, tid, amount, now()))

    def settle(self, request: str, tokens: int | None) -> bool:
        """用收到的真实回执替换预留量。迟到或重复回执只能结算到原账号一次。"""
        if type(tokens) is not int or tokens < 0:
            return False
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT task_id,kind,reserved FROM quota_requests
                WHERE request=? AND tokens IS NULL""", (request,)).fetchone()
            if not row:
                return False
            tid, kind, reserved = row
            db.execute("UPDATE quota_requests SET tokens=?,reserved=0,settled_at=? WHERE request=?",
                       (tokens, now(), request))
            if kind == "research":
                task = self.store._get_task(db, tid)
                usage = task["usage"]
                usage["tokens"] += tokens
                usage["reserved_tokens"] = max(0, usage.get("reserved_tokens", 0) - reserved)
                task["updated_at"] = now()
                self.store._save_task(db, task)
            return True

    def chat_totals(self, tid: str) -> dict:
        """即时显示新账本的助手用量，旧助手数据由对话库保留，避免双写。"""
        with self.store.connect() as db:
            row = db.execute("""SELECT COUNT(*),COALESCE(SUM(tokens),0),COALESCE(SUM(reserved),0),
                COUNT(*)-COUNT(tokens) FROM quota_requests WHERE task_id=? AND kind='chat'""", (tid,)).fetchone()
            return dict(zip(("calls", "tokens", "reserved", "unsettled"), row))
