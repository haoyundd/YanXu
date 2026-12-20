"""对话独立存储。会话删除不会回退用量，研究任务从不读取聊天记录。"""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
import sqlite3
from uuid import uuid4

from ..agent.worker import WorkerFileLock
from ..storage import now


MAX_CALLS = 30
MAX_TOKENS = 100_000
MAX_OUTPUT = 1400


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class ChatStore:
    """本机各进程共享上限，执行者文件锁用于识别服务被强制结束的回答。"""

    def __init__(self, root):
        self.root = root
        self.ledger = None
        self.path = root / "chat-v2.sqlite3"
        self.owner = uuid4().hex
        self.lock = WorkerFileLock(root / f"chat-{self.owner}.lock")
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY, task TEXT NOT NULL, title TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS sessions ON conversations(task, updated_at);
                CREATE TABLE IF NOT EXISTS messages (
                    seq INTEGER PRIMARY KEY, conversation TEXT REFERENCES conversations(id) ON DELETE CASCADE,
                    request TEXT NOT NULL, role TEXT NOT NULL, status TEXT NOT NULL,
                    body TEXT NOT NULL, created_at TEXT NOT NULL, owner TEXT);
                CREATE INDEX IF NOT EXISTS turns ON messages(conversation,seq);
                CREATE UNIQUE INDEX IF NOT EXISTS by_request ON messages(request,role);
                CREATE UNIQUE INDEX IF NOT EXISTS one_answer ON messages(conversation) WHERE status='streaming';
                CREATE TABLE IF NOT EXISTS usage (
                    request TEXT PRIMARY KEY, task TEXT NOT NULL, reserved INTEGER NOT NULL,
                    tokens INTEGER, created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS spend ON usage(task);
            """)

    @contextmanager
    def connect(self, write=False):
        """短事务避免持锁等待模型或网络返回。"""
        with closing(sqlite3.connect(self.path, timeout=6)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    def startup(self):
        """只标记已退出进程持有的请求，别的工作台仍在生成的回答保持原状。"""
        if not self.lock.acquire():
            raise RuntimeError("无法取得会话进程锁")
        with self.connect(True) as db:
            owners = db.execute("SELECT DISTINCT owner FROM messages WHERE status='streaming'").fetchall()
            for row in owners:
                owner = row["owner"]
                if not owner or not owner.isalnum() or owner == self.owner:
                    continue
                lock = WorkerFileLock(self.root / f"chat-{owner}.lock")
                if lock.acquire():
                    try:
                        db.execute("UPDATE messages SET status='interrupted', owner=NULL "
                                   "WHERE owner=? AND status='streaming'", (owner,))
                    finally:
                        lock.release()
                        lock.path.unlink(missing_ok=True)

    def shutdown(self):
        """服务退出时给未结算回答留下可识别状态和保守的预算占用。"""
        with self.connect(True) as db:
            db.execute("UPDATE messages SET status='interrupted',owner=NULL WHERE owner=? AND status='streaming'",
                       (self.owner,))
        self.lock.release()
        self.lock.path.unlink(missing_ok=True)

    @staticmethod
    def _session(db, tid, cid):
        row = db.execute("SELECT * FROM conversations WHERE id=? AND task=?", (cid, tid)).fetchone()
        if not row:
            raise KeyError("当前任务没有此会话")
        return dict(row)

    def create(self, tid):
        with self.connect(True) as db:
            cid, date = uuid4().hex, now()
            db.execute("INSERT INTO conversations VALUES(?,?,?,?,?)", (cid, tid, "新对话", date, date))
            return self._session(db, tid, cid)

    def list(self, tid):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM conversations WHERE task=? ORDER BY updated_at DESC",
                                                (tid,))]

    def delete(self, tid, cid):
        """仅清除指定会话和它的消息，保留每次模型请求的独立用量账。"""
        with self.connect(True) as db:
            self._session(db, tid, cid)
            if db.execute("SELECT 1 FROM messages WHERE conversation=? AND status='streaming'", (cid,)).fetchone():
                raise ValueError("请先停止正在生成的回答")
            db.execute("DELETE FROM conversations WHERE id=? AND task=?", (cid, tid))

    @staticmethod
    def _usage(db, tid):
        row = db.execute("SELECT COUNT(*),COALESCE(SUM(tokens),0),COALESCE(SUM(reserved),0),"
                         "COUNT(*)-COUNT(tokens) FROM usage WHERE task=?", (tid,)).fetchone()
        return {"calls": row[0], "tokens": row[1], "reserved": row[2], "unsettled": row[3],
                "max_calls": MAX_CALLS, "max_tokens": MAX_TOKENS}

    def usage(self, tid):
        """保留登录前的对话明细，新调用只在个人总账结算一次。"""
        with self.connect() as db:
            data = self._usage(db, tid)
        if self.ledger is not None:
            for key, amount in self.ledger.chat_totals(tid).items():
                data[key] += amount
            data.update(max_tokens=None, max_calls=None, shared=True)
        return data

    def messages(self, tid, cid, before=None, limit=40):
        """倒序取页，正序显示；每条消息携带当时的正文版本和选区。"""
        with self.connect() as db:
            self._session(db, tid, cid)
            rows = db.execute("SELECT * FROM messages WHERE conversation=? AND seq<? ORDER BY seq DESC LIMIT ?",
                              (cid, before if before is not None else 2 ** 63 - 1, limit + 1)).fetchall()
            items = [{**json.loads(r["body"]), "role": r["role"], "seq": r["seq"], "status": r["status"],
                      "request_id": r["request"], "created_at": r["created_at"]} for r in reversed(rows[:limit])]
            return {"messages": items, "has_more": len(rows) > limit}

    def start(self, tid, cid, rid, question, pending):
        """成对登记提问和回答占位，同一会话只允许一个生成请求。"""
        with self.connect(True) as db:
            session = self._session(db, tid, cid)
            date = now()
            title = session["title"]
            if not db.execute("SELECT 1 FROM messages WHERE conversation=?", (cid,)).fetchone():
                title = " ".join(question["text"].split())[:30]
            try:
                for role, status, body in (("user", "complete", question), ("assistant", "streaming", pending)):
                    db.execute("INSERT INTO messages(conversation,request,role,status,body,created_at,owner)"
                               " VALUES(?,?,?,?,?,?,?)",
                               (cid, rid, role, status, encode(body), date, self.owner if role == "assistant" else None))
            except sqlite3.IntegrityError:
                raise ValueError("此会话正在回答，请先停止或等待完成") from None
            db.execute("UPDATE conversations SET title=?, updated_at=? WHERE id=?", (title, date, cid))

    def dismiss(self, tid, rid):
        """将已取消的建议折叠在原会话里，不修改科研任务、原文或用量。"""
        with self.connect(True) as db:
            row = db.execute("SELECT m.seq, m.body FROM messages m JOIN conversations c ON m.conversation=c.id "
                             "WHERE c.task=? AND m.request=? AND m.role='assistant' AND m.status='complete'",
                             (tid, rid)).fetchone()
            if not row:
                raise KeyError("当前任务没有这条已完成的回答")
            body = json.loads(row["body"])
            if not body.get("proposal"):
                raise ValueError("该回答没有修订建议")
            body["proposal"]["dismissed"] = True
            db.execute("UPDATE messages SET body=? WHERE seq=?", (encode(body), row["seq"]))
            return body["proposal"]["proposal_id"]

    def reserve(self, tid, rid, amount):
        """发送前一次性预留保守上限，未收到供应商回执时不假设零消耗。"""
        if self.ledger is not None:
            self.ledger.reserve(tid, rid, "chat", amount)
            return
        with self.connect(True) as db:
            usage = self._usage(db, tid)
            if usage["calls"] >= MAX_CALLS or usage["tokens"] + usage["reserved"] + amount > MAX_TOKENS:
                raise ValueError("本任务的对话模型余额不足，仍可用本地查证")
            db.execute("INSERT INTO usage VALUES(?,?,?,NULL,?)", (rid, tid, amount, now()))

    def finish(self, rid, status, body, tokens=None):
        """结束状态只写一次，迟到结果不会将已停止的消息覆盖为完成。"""
        if self.ledger is not None:
            self.ledger.settle(rid, tokens)
        with self.connect(True) as db:
            result = db.execute("UPDATE messages SET body=?,status=?,owner=NULL "
                                "WHERE request=? AND role='assistant' AND owner=? AND status='streaming'",
                                (encode(body), status, rid, self.owner))
            if self.ledger is None and result.rowcount and type(tokens) is int and tokens >= 0:
                db.execute("UPDATE usage SET tokens=?,reserved=0 WHERE request=?", (tokens, rid))
