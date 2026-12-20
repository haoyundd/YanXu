"""以单个本地数据库保存运行、审阅凭据和事件。"""

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import json
import sqlite3
from uuid import uuid4


def encode(value):
    """按统一的 JSON 表示保存契约对象。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


class RunStore:
    """每次写入持有短事务，正文和对应事件同时提交。"""

    def __init__(self, directory, create=False):
        """打开指定运行目录，自行区分初建和恢复。"""
        self.directory = Path(directory).resolve()
        self.path = self.directory / "run.sqlite3"
        if create:
            self.directory.mkdir(parents=True, exist_ok=True)
        elif not self.path.is_file():
            raise ValueError("运行不存在，请先 init")

    @contextmanager
    def transaction(self, write=False):
        """在异常时统一回滚，避免写入半个审阅或事件。"""
        connection = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        try:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self, state):
        """初始化可能被重复调用，但已存在的运行不可覆盖。"""
        with self.transaction(write=True) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS state (key INTEGER PRIMARY KEY CHECK(key=1), revision INTEGER NOT NULL, body TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS packets (id TEXT PRIMARY KEY, revision INTEGER NOT NULL, body TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0)")
            conn.execute("CREATE TABLE IF NOT EXISTS events (sequence INTEGER PRIMARY KEY, revision INTEGER NOT NULL, time TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL)")
            if conn.execute("SELECT 1 FROM state").fetchone():
                raise ValueError("运行已存在")
            self.save(conn, 1, state, "initialized", {"run_id": state["run_id"]})

    @staticmethod
    def load(conn):
        """读取同一事务视图内的修订号与状态。"""
        row = conn.execute("SELECT revision,body FROM state WHERE key=1").fetchone()
        if row is None:
            raise ValueError("运行尚未初始化")
        return row[0], json.loads(row[1])

    @staticmethod
    def save(conn, revision, state, kind, details):
        """保存变更原因，重放时可区分提交、重审和材料更新。"""
        conn.execute("INSERT INTO state VALUES (1,?,?) ON CONFLICT(key) DO UPDATE SET revision=excluded.revision, body=excluded.body",
                     (revision, encode(state)))
        conn.execute("INSERT INTO events(revision,time,kind,body) VALUES (?,?,?,?)",
                     (revision, datetime.now(timezone.utc).isoformat(), kind, encode(details)))

    @staticmethod
    def issue(conn, revision, packet):
        """签发绑定当前修订号的唯一工作包。"""
        identifier = uuid4().hex
        conn.execute("INSERT INTO packets(id,revision,body) VALUES (?,?,?)",
                     (identifier, revision, encode(packet)))
        return identifier

    @staticmethod
    def packet(conn, identifier, revision):
        """拒绝未知、已用和过期工作包，包括并发迟到结果。"""
        row = conn.execute("SELECT revision,body,used FROM packets WHERE id=?", (identifier,)).fetchone()
        if not row or row[0] != revision or row[2]:
            raise ValueError("工作包已过期、已提交或不存在，请重新领取")
        return json.loads(row[1])

    @staticmethod
    def trace(conn, identifier, packet):
        """同步记录实际取证，取证本身不推进运行版本。"""
        conn.execute("UPDATE packets SET body=? WHERE id=?", (encode(packet), identifier))

    @staticmethod
    def consume(conn, identifier):
        """与工作结果共同提交，一份工作包只能成功一次。"""
        conn.execute("UPDATE packets SET used=1 WHERE id=?", (identifier,))

    @staticmethod
    def events(conn, after=0):
        """按本地事件序号导出，可从指定游标增量消费。"""
        return [{"sequence": n, "revision": rev, "time": time, "kind": kind, "details": json.loads(body)}
                for n, rev, time, kind, body in conn.execute(
                    "SELECT sequence,revision,time,kind,body FROM events WHERE sequence>? ORDER BY sequence", (after,))]
