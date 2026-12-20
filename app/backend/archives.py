"""工作台的历史档案索引。只读现有文件，不实例化旧应用、调度器或科研 CLI。"""

from __future__ import annotations

from contextlib import contextmanager, closing
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time

from .storage import V5Store


@contextmanager
def read_database(path: Path, *, archived: bool):
    """不创建数据库或更改日志模式。已封存且无 WAL 的文件按不可变快照读取。"""
    uri = path.resolve().as_uri() + "?mode=ro"
    wal = path.with_name(path.name + "-wal")
    if archived and (not wal.exists() or not wal.stat().st_size):
        uri += "&immutable=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=4)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        yield conn


class ArchiveStore(V5Store):
    """只复用原来的查询和事件脱敏逻辑，不运行有写入行为的 Store 构造函数。"""

    def __init__(self, database: Path):
        self.root = database.parent.resolve()
        self.database = database

    def connect(self):
        return read_database(self.database, archived=True)

    def run_dir(self, run_id: str) -> Path:
        """档案内的目录链接不能跳出当前任务范围。"""
        folder = super().run_dir(run_id)
        if folder.resolve() != folder or (folder / "v5").resolve() != folder / "v5":
            raise KeyError("原任务路径已变化")
        return folder


@dataclass(frozen=True)
class Entry:
    """来源由服务端维护，浏览器只提供已登记的任务编号。"""

    store: V5Store
    task_id: str
    origin: str = "workspace"
    label: str = "本机工作台"

    @property
    def folder(self) -> Path:
        return self.store.run_dir(self.task_id)

    @property
    def readonly(self) -> bool:
        return self.origin != "workspace"

    @property
    def source_key(self) -> str:
        """目录来自服务器索引，数据库来源变化时不能沿用同一任务编号的旧授权。"""
        if not self.readonly:
            return "live"
        path = os.path.normcase(str(self.store.database.resolve()))
        return sha256(path.encode("utf-8")).hexdigest()

    @property
    def legacy(self) -> bool:
        return self.origin == "legacy"

    def present(self, task: dict) -> dict:
        """不将内部队列参数、修订指令副本及本地绝对路径送往任务列表。"""
        fields = ("id", "task_id", "title", "created_at", "updated_at", "source_count", "min_chars",
                  "usage", "status", "stage", "error", "error_type", "run_id", "thread_id",
                  "active_seconds", "runtime_seconds", "interrupt", "attempt", "error_type", "required_tokens")
        return {**{k: task[k] for k in fields if k in task}, "origin": self.origin,
                "archive_label": self.label, "readonly": self.readonly}


def default_archives(store: V5Store, project: bool):
    """限定在工作台档案目录和同一项目的评测根。独立包不依赖源码或携带历史数据。"""
    roots = [store.root / "archives"]
    if project:
        if getattr(sys, "frozen", False):
            base = Path(sys.executable).resolve().parent
            roots.append(base / "archives")
            repo = next((p for p in base.parents if (p / "app/launcher.py").is_file()
                         and (p / "outputs").is_dir()), None)
        else:
            repo = Path(__file__).resolve().parents[2]
        if repo:
            roots.extend([repo / "outputs", repo / "app/.runtime"])
        if os.environ.get("LOCALAPPDATA"):
            roots.append(Path(os.environ["LOCALAPPDATA"]) / "ResearchConsole")
    return roots


class Catalog:
    """本机任务优先，再按任务身份去重。只扫描约定的目录层级，不接收任意磁盘路径。"""

    def __init__(self, store: V5Store, roots):
        self.store = store
        self.roots = [Path(p).resolve() for p in roots]
        self._entries: dict[str, Entry] = {}
        self._conflicts: set[str] = set()
        self._recent: list[dict] = []
        self._lock = threading.RLock()
        self._until = 0.0
        self.unavailable = 0

    def _candidates(self):
        """支持工程评测目录、旧工作台和独立包旁边的 archives/名称/runtime。"""
        for root in self.roots:
            if not root.is_dir():
                continue
            folders = [root]
            if root.name == "outputs":
                folders.extend(sorted(root.glob("yanxu-*/runtime")))
            elif root.name == "archives":
                folders.extend(sorted(root.glob("*/runtime")))
                folders.extend(sorted(root.glob("*")))
            for folder in folders:
                for name in ("tasks-v5.sqlite3", "tasks.sqlite3"):
                    file = folder / name
                    if file.is_file() and file.resolve().is_relative_to(root) and file.resolve() != self.store.database:
                        yield file.resolve()

    def refresh(self, *, force=False):
        """列表定时刷新仅查询活动库。手动刷新可立即发现新增档案。"""
        with self._lock:
            if not force and time.monotonic() < self._until:
                return
            entries, recent, skipped, conflicts = {}, [], 0, set()
            for path in dict.fromkeys(self._candidates()):
                old = path.name == "tasks.sqlite3"
                origin = "legacy" if old else "archive"
                label = path.parents[1].name if path.parent.name == "runtime" else path.parent.name
                if old:
                    label = "旧版工作台 · " + label
                try:
                    reader = ArchiveStore(path)
                    # 已有账号归属的数据库不可当作单用户旧档案认领，避免跨工作台导入他人数据。
                    with reader.connect() as source:
                        if source.execute("SELECT 1 FROM sqlite_master WHERE name='task_owners'").fetchone():
                            continue
                    for task in reader.list_tasks():
                        tid = task["id"]
                        if not re.fullmatch(r"[0-9a-f]{32}", tid):
                            continue
                        if tid in entries:
                            conflicts.add(tid)
                            continue
                        entry = Entry(reader, tid, origin, label)
                        if not entry.folder.is_dir():
                            skipped += 1
                            continue
                        entries[tid] = entry
                        recent.append(entry.present(task))
                except (OSError, sqlite3.Error, KeyError, ValueError, TypeError):
                    skipped += 1
            self._entries, self._recent, self.unavailable = entries, recent, skipped
            self._conflicts = conflicts
            self._until = time.monotonic() + 30

    def archive_sources(self, *, refresh=False) -> dict[str, str]:
        """首次设置记录当时可确定的档案来源，以后新发现的档案默认不可见。"""
        with self._lock:
            self.refresh(force=refresh)
            return {tid: "conflict" if tid in self._conflicts else entry.source_key
                    for tid, entry in self._entries.items()}

    def tasks(self, *, refresh=False, owned: dict | None = None):
        """历史与本地只在列表上合并，不迁移任务、运行身份或密钥。"""
        self.refresh(force=refresh)
        live = {t["id"]: Entry(self.store, t["id"]).present(t) for t in self.store.list_tasks()
                if owned is None or owned.get(t["id"]) == "live"}
        sources = self.archive_sources() if owned is not None else {}
        return sorted([*live.values(), *(t for t in self._recent if t["id"] not in live
                      and (owned is None or (t["id"] in owned and owned[t["id"]] == sources.get(t["id"]))))],
                      key=lambda t: t.get("updated_at", ""), reverse=True)

    def entry(self, task_id: str) -> Entry:
        """任务不存在时拒绝读取，不能通过路径碰撞访问未登记档案。"""
        if not re.fullmatch(r"[0-9a-f]{32}", task_id):
            raise KeyError("任务不存在")
        try:
            self.store.get(task_id)
            return Entry(self.store, task_id)
        except KeyError:
            self.refresh()
            if task_id not in self._entries or task_id in self._conflicts:
                raise KeyError("没有找到当前研究档案") from None
            return self._entries[task_id]
