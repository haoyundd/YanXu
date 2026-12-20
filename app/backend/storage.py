"""应用元数据使用 SQLite，科研正文与审阅仍以原有 RUN 检查点为准。"""

from __future__ import annotations

import ctypes
import json
import os
import re
import sqlite3
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


DEFAULTS = {"model": "deepseek-flash", "max_calls": 300, "max_tokens": 3000000,
            "max_seconds": 3600, "max_revisions": 3}


def now() -> str:
    """统一保存带时区的时间，由前端按用户时区呈现。"""
    return datetime.now(timezone.utc).isoformat()


def atomic_json(path: Path, data: object) -> None:
    """先完整落盘再替换，防止中断后读到半份 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path: Path, default=None):
    """缺失返回缺省值，损坏记录明确抛错，不伪造空状态。"""
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def redact(value: str) -> str:
    """在日志边界隐藏常见密钥及鉴权字段。"""
    text = re.sub(r"sk-[A-Za-z0-9_-]{12,}", "[已隐藏凭据]", str(value))
    return re.sub(r"(?i)Bearer\s+[^\s\"']+", "Bearer [已隐藏]", text)


def _protect(data: bytes, decrypt: bool = False) -> bytes:
    """使用 Windows 当前用户 DPAPI 加密，密文不能移交其他账户使用。"""
    if sys.platform != "win32":
        raise ValueError("此平台请通过 DEEPSEEK_API_KEY 环境变量配置密钥")

    class Blob(ctypes.Structure):
        """映射 Windows DATA_BLOB，保留缓冲区至调用结束。"""
        _fields_ = [("size", ctypes.c_ulong), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    function = ctypes.windll.crypt32.CryptUnprotectData if decrypt else ctypes.windll.crypt32.CryptProtectData
    # CRYPTPROTECT_UI_FORBIDDEN 保证本地服务不会弹出交互凭据窗口。
    ok = function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target))
    if not ok:
        raise ValueError("Windows 凭据保护失败，请重新配置密钥")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        ctypes.windll.kernel32.LocalFree(target.data)


class Store:
    """保存任务外壳和追加事件；不另存一份科研审计结论。"""

    # 只有 Web 实例绑定账号服务。独立的离线评测和只读档案不使用平台账号。
    accounts = None

    def __init__(self, root: Path | str | None = None, *, recover_on_start: bool = True,
                 database_name: str = "tasks.sqlite3"):
        """初始化目录与表结构，异常退出的运行在下次启动时标记为可恢复。"""
        default = (Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ResearchConsole"
                   if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1] / ".runtime")
        # 冻结程序将运行数据放入当前用户目录，发布目录仅保存程序，避免把任务与凭据混入安装包。
        self.root = Path(root or os.environ.get("RESEARCH_APP_DATA", default)).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / database_name
        with self.connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL, data TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS events_task ON events(task_id, seq);
            """)
        if recover_on_start:
            for task in self.list_tasks():
                if task["status"] in {"running", "pausing"}:
                    self.update(task["id"], status="paused", error="服务已重启，可从有效检查点继续")

    @contextmanager
    def connect(self):
        """短连接避免线程共享连接，WAL 允许界面读取与任务写入并行。"""
        connection = sqlite3.connect(self.database, timeout=15)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            with connection:
                yield connection
        finally:
            connection.close()

    def run_dir(self, run_id: str) -> Path:
        """任务编号只允许程序生成的 UUID，禁止利用路径穿越读取其他文件。"""
        if not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise ValueError("无效任务编号")
        return self.root / "runs" / run_id

    def create(self, title: str, instructions: str, min_chars: int) -> dict:
        """创建任务元数据，材料与执行记录分别存于此任务目录。"""
        identifier = uuid.uuid4().hex
        return self._create_task(identifier, title, instructions, min_chars, {})

    def _create_task(self, identifier: str, title: str, instructions: str, min_chars: int, identity: dict,
                     *, owner: str | None = None, budget: int | None = None) -> dict:
        """在创建工作区时同步登记任务身份，避免对外暴露不完整的任务行。"""
        task = {"id": identifier, "title": title, "instructions": instructions, "min_chars": min_chars,
                "status": "ready", "stage": "materials", "created_at": now(), "updated_at": now(),
                "usage": {"calls": 0, "tokens": 0}, "source_count": 0, "error": None, **identity}
        with self.connect() as connection:
            if self.accounts is not None:
                # 归属、预算和任务行一起提交，越权请求或额度不足不落任务和文件。
                connection.execute("BEGIN IMMEDIATE")
                limit = self.accounts.quota.register(connection, identifier, owner, budget)
                task["run_settings"] = {**{k: v for k, v in self.settings().items() if k in DEFAULTS},
                                        "max_tokens": limit}
            (self.run_dir(identifier) / "materials").mkdir(parents=True)
            connection.execute("INSERT INTO tasks VALUES (?,?)", (identifier, json.dumps(task, ensure_ascii=False)))
        return task

    def get(self, run_id: str) -> dict:
        """读取指定任务，不存在时显式返回查找失败。"""
        with self.connect() as connection:
            return self._get_task(connection, run_id)

    def _get_task(self, connection: sqlite3.Connection, task_id: str) -> dict:
        """在调用方当前事务内读取任务，用于原子状态转换。"""
        self.run_dir(task_id)
        row = connection.execute("SELECT data FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            raise KeyError("任务不存在")
        return json.loads(row[0])

    def _save_task(self, connection: sqlite3.Connection, task: dict) -> None:
        """把任务快照写入调用方当前事务。"""
        connection.execute("UPDATE tasks SET data=? WHERE id=?", (json.dumps(task, ensure_ascii=False), task["id"]))

    def list_tasks(self) -> list[dict]:
        """按创建时间倒序列出任务，不读取大体积材料。"""
        with self.connect() as connection:
            rows = connection.execute("SELECT data FROM tasks ORDER BY rowid DESC").fetchall()
        return [json.loads(row[0]) for row in rows]

    def update(self, run_id: str, **values) -> dict:
        """先取得写事务再读改写，避免多个进程相互覆盖任务字段。"""
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = self._get_task(connection, run_id)
            task.update(values, updated_at=now())
            self._save_task(connection, task)
            return task

    def event(self, run_id: str, kind: str, message: str, **details) -> None:
        """记录可展示事件，仅收录摘要及结构化结果，不保存模型思维文本。"""
        with self.connect() as connection:
            self._add_event(connection, run_id, kind, message, details)

    def _add_event(self, connection: sqlite3.Connection, task_id: str, kind: str, message: str, details: dict) -> None:
        """向当前事务追加已脱敏的事件，状态与事件可一起提交。"""
        entry = {"time": now(), "kind": kind, "message": redact(message), **details}
        # 对最终序列化结果再脱敏一次，覆盖 details 中的嵌套错误信息，而不只处理 message。
        safe = redact(json.dumps(entry, ensure_ascii=False))
        connection.execute("INSERT INTO events(task_id,data) VALUES (?,?)", (task_id, safe))

    def events(self, run_id: str, after: int | None = None, limit: int = 300) -> list[dict]:
        """按顺序分页返回事件，为 SSE 提供单调递增游标。"""
        with self.connect() as connection:
            if after is None:
                rows = connection.execute("SELECT seq,data FROM events WHERE task_id=? ORDER BY seq DESC LIMIT ?",
                                          (run_id, limit)).fetchall()[::-1]
            else:
                rows = connection.execute("SELECT seq,data FROM events WHERE task_id=? AND seq>? ORDER BY seq LIMIT ?",
                                          (run_id, after, limit)).fetchall()
        return [{**json.loads(data), "id": seq} for seq, data in rows]

    def api_key(self) -> str:
        """用户在应用中明确保存的凭据优先，未保存时使用环境变量。"""
        path = self.root / "credential.bin"
        if path.exists():
            return _protect(path.read_bytes(), decrypt=True).decode("utf-8")
        return os.environ.get("DEEPSEEK_API_KEY", "").strip()

    def settings(self) -> dict:
        """对外始终只返回是否已配置，不返回密钥或密文路径。"""
        data = {**DEFAULTS, **read_json(self.root / "settings.json", {})}
        try:
            configured = bool(self.api_key())
        except ValueError:
            configured = False
        return {**data, "configured": configured}

    def save_settings(self, values: dict) -> dict:
        """校验设置并分离密钥存储，空密钥表示保持现有凭据。"""
        current = {k: v for k, v in self.settings().items() if k in DEFAULTS}
        for key in DEFAULTS:
            if key in values:
                value = values[key]
                if key == "model":
                    if value not in {"deepseek-flash", "deepseek-v4-pro", "deepseek-chat", "deepseek-reasoner"}:
                        raise ValueError("请选择受支持的 DeepSeek 模型")
                elif type(value) is not int or not (1 <= value <= {"max_calls": 2000, "max_tokens": 100000000,
                                                                 "max_seconds": 86400, "max_revisions": 20}[key]):
                    raise ValueError(f"{key} 超出允许范围")
                current[key] = value
        # 设置 JSON 只保存白名单参数；凭据另存当前 Windows 账户绑定密文，不能随包迁移复用。
        key = values.get("api_key", "").strip()
        if key:
            if not re.fullmatch(r"sk-[A-Za-z0-9_-]{12,200}", key):
                raise ValueError("密钥格式无效")
            (self.root / "credential.bin").write_bytes(_protect(key.encode("utf-8")))
        atomic_json(self.root / "settings.json", current)
        return self.settings()


ACTIVE_STATUSES = {"queued", "running", "pausing", "cancelling"}
CLAIMED_STATUSES = {"running", "pausing", "cancelling"}
FINAL_STATUSES = {"paused", "waiting_human", "review", "incomplete", "completed", "failed", "cancelled"}


class V5Store(Store):
    """保存新版独立的任务、执行版本和可恢复队列。科研成果继续存放在任务目录。"""

    @staticmethod
    def data_root(root: Path | str | None = None) -> Path:
        """升级前先定位原库，确保备份与实际打开的数据目录一致。"""
        default = (Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ResearchConsoleV5"
                   if sys.platform == "win32" else Path(__file__).resolve().parents[1] / ".runtime-v5")
        return Path(root or os.environ.get("RESEARCH_APP_V5_DATA", default)).resolve()

    def __init__(self, root: Path | str | None = None):
        """初始化新版数据库，只有取得 Worker 文件锁的进程才能恢复运行中记录。"""
        super().__init__(self.data_root(root), recover_on_start=False,
                         database_name="tasks-v5.sqlite3")
        with self.connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS worker_runs(
                    run_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, thread_id TEXT NOT NULL,
                    status TEXT NOT NULL, enqueued_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
                    attempt INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS worker_runs_queue ON worker_runs(status, enqueued_at);
                CREATE INDEX IF NOT EXISTS worker_runs_task ON worker_runs(task_id);
                CREATE TABLE IF NOT EXISTS revision_requests(
                    task_id TEXT NOT NULL, proposal_id TEXT NOT NULL, signature TEXT NOT NULL,
                    run_id TEXT NOT NULL, report_revision INTEGER NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY(task_id, proposal_id));
            """)

    def create(self, title: str, instructions: str, min_chars: int, *,
               owner: str | None = None, budget: int | None = None) -> dict:
        """创建稳定的任务和图线程身份，首次真正开始工作时再分配 Run。"""
        task_id = uuid.uuid4().hex
        return self._create_task(task_id, title, instructions, min_chars, {
            "task_id": task_id, "thread_id": uuid.uuid4().hex, "run_id": None, "attempt": 0,
            "interrupt": None, "resume_input": None,
        }, owner=owner, budget=budget)

    def _task_event(self, connection: sqlite3.Connection, task: dict, kind: str, message: str, details: dict) -> None:
        """由宿主关联任务、执行版本和图线程，其他事件字段由调用方提供。"""
        self._add_event(connection, task["task_id"], kind, message, {
            **details, "task_id": task["task_id"], "run_id": task["run_id"], "thread_id": task["thread_id"],
        })

    def event(self, task_id: str, kind: str, message: str, **details) -> None:
        """追加当前任务的结构化事件，原有 SSE 游标继续有效。"""
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = self._get_task(connection, task_id)
            self._task_event(connection, task, kind, message, details)

    def list_runs(self, task_id: str) -> list[dict]:
        """按从新到旧返回任务的执行版本和领取次数。"""
        with self.connect() as connection:
            self._get_task(connection, task_id)
            connection.row_factory = sqlite3.Row
            rows = connection.execute("SELECT * FROM worker_runs WHERE task_id=? ORDER BY rowid DESC", (task_id,))
            return [dict(row) for row in rows]

    def phase_usage(self, task_id: str) -> list[dict]:
        """按运行和调用开始时的科研阶段汇总完整事件流，只累计实际收到的 Token。"""
        phases = {}
        totals = {}
        pending = {}
        with self.connect() as connection:
            self._get_task(connection, task_id)
            # 用一次有序查询读取一致快照，不受工作台事件分页或近期事件条数限制。
            rows = connection.execute("SELECT data FROM events WHERE task_id=? ORDER BY seq", (task_id,))
            for (data,) in rows:
                event = json.loads(data)
                kind, run_id = event["kind"], event.get("run_id")
                if kind == "packet_ready":
                    phase = event.get("packet_kind")
                    phases[run_id] = phase if phase in ("research", "report", "forward", "reverse", "global") else "unknown"
                    continue
                span_id = event.get("span_id")
                if kind == "model_start":
                    phase = phases.get(run_id, "unknown")
                    row = totals.setdefault((run_id, phase), {
                        "run_id": run_id, "phase": phase, "calls": 0, "tokens": 0, "unsettled": 0,
                    })
                    row["calls"] += 1
                    row["unsettled"] += 1
                    if span_id:
                        pending[(run_id, span_id)] = row
                elif kind in ("model_end", "model_error"):
                    # 回执可能晚于阶段切换。无回执仍计未结算，零用量回执有效，重复回执只计一次。
                    tokens = event.get("tokens")
                    if type(tokens) is int and tokens >= 0:
                        row = pending.pop((run_id, span_id), None)
                        if row is not None:
                            row["tokens"] += tokens
                            row["unsettled"] -= 1
        return list(totals.values())

    def _transition(self, connection: sqlite3.Connection, task: dict, status: str,
                    kind: str, message: str, **fields) -> dict:
        """在一个事务内提交任务、执行版本和状态事件。"""
        previous = task["status"]
        timestamp = now()
        task.update(fields, status=status, updated_at=timestamp)
        self._save_task(connection, task)
        if task["run_id"] is not None:
            connection.execute("UPDATE worker_runs SET status=?, finished_at=? WHERE run_id=?",
                               (status, timestamp if status in FINAL_STATUSES else None, task["run_id"]))
        self._task_event(connection, task, kind, message, {
            "previous_status": previous, "status": status, "attempt": task["attempt"],
        })
        return task

    @staticmethod
    def revision_receipt(connection, task_id: str, proposal: dict) -> dict | None:
        """双击或断网重发返回原回执，不能复用同一编号投递不同的指令。"""
        row = connection.execute("SELECT signature,run_id,report_revision,created_at FROM revision_requests "
                                 "WHERE task_id=? AND proposal_id=?", (task_id, proposal["proposal_id"])).fetchone()
        if not row:
            return None
        if row[0] != proposal["signature"]:
            raise ValueError("这条建议已经提交过，修改内容请重新生成建议")
        return {"task_id": task_id, "proposal_id": proposal["proposal_id"], "run_id": row[1],
                "report_revision": row[2], "enqueued_at": row[3], "duplicate": True}

    def revision_receipts(self, task_id: str, proposal_ids: list[str]) -> dict:
        """按当前会话页的建议批量查入队凭据，回放无需复制任务正文或改写旧消息。"""
        if not proposal_ids:
            return {}
        marks = ",".join("?" for _ in proposal_ids)
        with self.connect() as db:
            rows = db.execute("SELECT proposal_id,run_id,report_revision,created_at FROM revision_requests "
                              f"WHERE task_id=? AND proposal_id IN ({marks})", (task_id, *proposal_ids))
            return {pid: {"run_id": run, "report_revision": rev, "enqueued_at": date}
                    for pid, run, rev, date in rows}

    def enqueue(self, task_id: str, *, resume_input: dict | None = None,
                revision_request: str | None = None, retry_limits: dict | None = None,
                proposal: dict | None = None) -> dict:
        """将任务放入持久队列。恢复与重试复用 Run 和 Thread，主动修订才另建 Run。"""
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = self._get_task(connection, task_id)
            if self.accounts is not None:
                from .quota import active_owner, balance
                uid = active_owner(connection, task_id)
                required = max(1, task.get("required_tokens") or 0)
                if balance(connection, uid)["available"] < required:
                    raise ValueError("个人额度不足，请联系管理员追加额度后手动继续")
                limit = (task.get("run_settings") or {}).get("max_tokens")
                used = task["usage"]["tokens"] + task["usage"].get("reserved_tokens", 0)
                if limit is not None and limit - used < required:
                    raise ValueError("单项预算不足，请先调整研究预算")
                task.pop("required_tokens", None)
                # 仍要走显式重试的工作包重建逻辑，沿用任务自己的上限。
                if retry_limits is not None and task.get("run_settings"):
                    retry_limits = task["run_settings"]
            if proposal:
                existing = self.revision_receipt(connection, task_id, proposal)
                if existing:
                    return existing
            if task["status"] in ACTIVE_STATUSES:
                raise ValueError("该任务已排队或正在执行，请勿重复启动")
            if revision_request is not None:
                if not revision_request.strip():
                    raise ValueError("请填写修订意见")
                task.update(revision_request=revision_request,
                            revision_request_id=proposal["proposal_id"] if proposal else uuid.uuid4().hex,
                            revision_scope=proposal["scope"] if proposal else None,
                            interrupt=None, resume_input=None)
            elif task["status"] in {"completed", "cancelled"}:
                raise ValueError("当前任务已结束，如需修订请提交明确意见")
            if resume_input is not None:
                if not task["interrupt"]:
                    raise ValueError("当前任务没有等待处理的人工确认")
                task["resume_input"] = resume_input
            elif task["interrupt"] and task["resume_input"] is None:
                raise ValueError("请先处理当前人工确认")

            if retry_limits is not None and task["status"] in {"failed", "incomplete", "review"}:
                # 明确重试时采用设置页最新的运行上限，既有用量和 Skill 修订约束继续生效。
                prior = task.get("run_settings") or {}
                # 仅保留独立评测已显式取消的累计限制。普通任务仍取更新后的设置值。
                task["run_settings"] = {**retry_limits, **{key: val for key, val in prior.items()
                                        if key == "max_revisions" or key in {"max_tokens", "max_seconds"} and val is None}}
                if task.get("error_type") in {"MissingResult", "GraphRecursionError", "missing_evidence"} or (
                    task.get("error") == "任务执行超时、步数耗尽或工作包没有有效结构化结果"
                ):
                    # 当前工作包补正或补查耗尽后须允许新回答，已完成的章节仍从图检查点续接。
                    task["packet_generation"] = uuid.uuid4().hex[:12]
            timestamp = now()
            if task["run_id"] is None or revision_request is not None:
                task.update(run_id=uuid.uuid4().hex, attempt=0)
                connection.execute("""
                    INSERT INTO worker_runs(run_id, task_id, thread_id, status, enqueued_at)
                    VALUES (?,?,?,?,?)
                """, (task["run_id"], task_id, task["thread_id"], "queued", timestamp))
            else:
                connection.execute("UPDATE worker_runs SET enqueued_at=? WHERE run_id=?", (timestamp, task["run_id"]))
            if proposal:
                connection.execute("INSERT INTO revision_requests VALUES (?,?,?,?,?,?)", (
                    task_id, proposal["proposal_id"], proposal["signature"], task["run_id"],
                    proposal["scope"]["report_revision"], timestamp))
                scope = proposal["scope"]
                self._task_event(connection, task, "revision_requested", "用户已确认修订范围", {
                    "target": scope.get("paragraph_id") or scope.get("chapter_id") or "report",
                    "summary": {"report_revision": scope["report_revision"],
                                "evidence_count": len(scope["evidence_ids"])}})
            result = self._transition(connection, task, "queued", "queued", "任务已加入执行队列", error=None)
            if proposal:
                return {**self.revision_receipt(connection, task_id, proposal), "duplicate": False, "status": "queued"}
            return result

    def claim(self) -> dict | None:
        """原子领取最早入队的运行并增加领取次数，同一工作不会被重复领取。"""
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("""
                SELECT task_id, run_id, attempt FROM worker_runs WHERE status='queued'
                ORDER BY enqueued_at, rowid LIMIT 1
            """).fetchone()
            if row is None:
                return None
            task_id, run_id, attempt = row
            task = self._get_task(connection, task_id)
            if self.accounts is not None:
                from .quota import active_owner, QuotaStop
                try:
                    active_owner(connection, task_id)
                except QuotaStop:
                    self._transition(connection, task, "paused", "paused", "账号已停用或归属待确认")
                    return None
            connection.execute("""
                UPDATE worker_runs SET attempt=?, started_at=COALESCE(started_at, ?) WHERE run_id=?
            """, (attempt + 1, now(), run_id))
            return self._transition(connection, task, "running", "run_started", "Worker 已领取任务",
                                    attempt=attempt + 1, error_type=None)

    def request_pause(self, task_id: str) -> dict:
        """排队任务可立即暂停，已领取任务等待当前调用到达安全边界。"""
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = self._get_task(connection, task_id)
            if task["status"] in {"paused", "pausing"}:
                return task
            if task["status"] == "queued":
                return self._transition(connection, task, "paused", "paused", "排队任务已暂停")
            if task["status"] == "running":
                return self._transition(connection, task, "pausing", "pause_requested", "将在安全边界暂停")
            raise ValueError("只有正在排队或运行中的任务可以暂停")

    def request_cancel(self, task_id: str) -> dict:
        """登记取消意图，已领取任务确认安全退出后才显示已取消。"""
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = self._get_task(connection, task_id)
            if task["status"] in {"cancelled", "cancelling"}:
                return task
            if task["status"] == "completed":
                raise ValueError("已完成的任务无需取消")
            if task["status"] in CLAIMED_STATUSES:
                return self._transition(connection, task, "cancelling", "cancel_requested", "将在安全边界取消")
            return self._transition(connection, task, "cancelled", "cancelled", "任务已取消",
                                    error=None, interrupt=None, resume_input=None)

    def finish(self, task_id: str, run_id: str, status: str, *, attempt: int | None = None, **details) -> dict:
        """提交同一执行版本的结果，用户控制指令优先于较晚返回的执行结果。"""
        if status not in FINAL_STATUSES:
            raise ValueError("任务执行回调返回了无效状态")
        if {"id", "task_id", "run_id", "thread_id", "attempt", "updated_at"} & details.keys():
            raise ValueError("任务执行回调不得改写任务身份")
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = self._get_task(connection, task_id)
            if (task["run_id"] != run_id or task["status"] not in CLAIMED_STATUSES
                    or (attempt is not None and task["attempt"] != attempt)):
                return task
            if task["status"] == "cancelling":
                return self._transition(connection, task, "cancelled", "cancelled", "已在安全边界取消",
                                        error=None, interrupt=None, resume_input=None)
            if task["status"] == "pausing":
                # 暂停与新图中断同时到达时保留新的确认要求，并清空上一次确认输入。
                fields = {}
                if status == "waiting_human" and details.get("interrupt"):
                    fields.update(interrupt=details["interrupt"], resume_input=None)
                return self._transition(connection, task, "paused", "paused", "已在安全边界暂停", error=None, **fields)
            if status == "waiting_human" and not details.get("interrupt"):
                raise ValueError("人工确认状态必须提供中断信息")
            if status == "waiting_human":
                details["resume_input"] = None
            if status in {"completed", "review", "cancelled"}:
                details.update(interrupt=None, resume_input=None)
            messages = {"paused": "任务已暂停", "waiting_human": "任务等待人工确认", "review": "已生成待审阅稿",
                        "incomplete": "任务部分完成", "completed": "报告已交付", "failed": "任务执行失败",
                        "cancelled": "任务已取消"}
            return self._transition(connection, task, status, status, messages[status], **details)

    def record_layout(self, task_id: str, *, accepted: bool) -> dict:
        """旧任务的版面等待可独立结束，新任务保留原来的内容交付状态。"""
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = self._get_task(connection, task_id)
            if task["status"] in ACTIVE_STATUSES:
                raise ValueError("任务正在执行，请稍后确认版面")
            if accepted and task["status"] == "waiting_human" and (task.get("interrupt") or {}).get("type") == "layout":
                return self._transition(connection, task, "completed", "completed", "报告已交付并完成版面核验",
                                        error=None, interrupt=None, resume_input=None, stage="delivery")
            return task

    def recover_interrupted(self) -> None:
        """持有 Worker 独占锁后恢复异常中断的工作，保留原 Run、确认输入和检查点。"""
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            interrupted = connection.execute("""
                SELECT task_id FROM worker_runs WHERE status IN ('running','pausing','cancelling')
                ORDER BY enqueued_at, rowid
            """).fetchall()
            for (task_id,) in interrupted:
                task = self._get_task(connection, task_id)
                if task["status"] == "pausing":
                    self._transition(connection, task, "paused", "paused", "服务停止后已确认暂停")
                elif task["status"] == "cancelling":
                    self._transition(connection, task, "cancelled", "cancelled", "服务停止后已确认取消",
                                     interrupt=None, resume_input=None)
                elif self.accounts is not None and connection.execute(
                        """SELECT 1 FROM quota_requests WHERE task_id=? AND kind='research'
                        AND tokens IS NULL LIMIT 1""", (task_id,)).fetchone():
                    self._transition(connection, task, "paused", "paused", "上次调用尚未结算，等待本人继续",
                                     error="上次调用缺少用量回执，已保留预留量，请核对后手动继续",
                                     error_type="unsettled")
                else:
                    self._transition(connection, task, "queued", "recovered", "中断任务已重新排队，将从检查点继续")
