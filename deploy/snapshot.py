"""把已初始化的本机工作台复制为 /data 专用迁移包。原库只读，永不复制登录态和平台密钥。"""
from __future__ import annotations

import argparse
from contextlib import closing
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import tarfile
from tempfile import TemporaryDirectory

from app.backend.archives import ArchiveStore, Catalog, read_database
from app.backend.storage import ACTIVE_STATUSES, DEFAULTS


def digest(path: Path) -> str:
    """流式计算摘要，长 PDF 不需要全部装入内存。"""
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def checked(path: Path, root: Path) -> Path:
    """拒绝符号链接、目录联接和指向工作台外的路径。"""
    relative = path.relative_to(root)
    if path.resolve(strict=True) != path or any(p.is_symlink() or p.is_junction()
                                               for p in [path, *path.parents] if p.is_relative_to(root)):
        raise ValueError("迁移目录包含链接")
    return relative


def backup(source: Path, target: Path) -> None:
    """用 SQLite 在线备份读取已提交的 WAL，并在副本检查完整性。"""
    with read_database(source, archived=False) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
        if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("数据库完整性校验未通过")


def files_for(root: Path, owners: dict[str, str]) -> tuple[set[Path], dict[str, str]]:
    """只收录已登记的任务及其独立交付物，按来源逐项换算 Linux 归属键。"""
    catalog = Catalog(ArchiveStore(root / "tasks-v5.sqlite3"), [root / "archives"])
    archive = catalog.archive_sources(refresh=True)
    files, mapped = set(), {}
    for task, old in owners.items():
        entry = catalog.entry(task)
        if old != entry.source_key or old == "conflict" or (entry.readonly and archive.get(task) != old):
            raise ValueError("原任务归属与档案来源不符")
        if entry.readonly:
            db = entry.store.database
            rel = checked(db, root)
            files.add(db)
            mapped[task] = sha256(str(PurePosixPath("/data") / rel.as_posix()).encode()).hexdigest()
        checked(entry.folder, root)
        for path in entry.folder.rglob("*"):
            checked(path, root)
            if path.is_dir() or path.name.endswith((".lock", "-shm", "-wal")):
                continue
            if path.suffix.lower() not in {".pdf", ".docx", ".xlsx", ".json", ".jsonl", ".sqlite3"}:
                raise ValueError("任务中发现未识别文件，需先核对类型")
            if path.name in {"settings.json", "credentials.json"} or path.name.startswith("."):
                raise ValueError("任务中发现不应迁移的配置文件")
            files.add(path)
        for doc in (root / "review-deliveries" / task).glob("*.docx"):
            checked(doc, root)
            files.add(doc)
    for db in {file for file in files if file.name in {"tasks-v5.sqlite3", "tasks.sqlite3"}}:
        with read_database(db, archived=True) as conn:
            if {tid for tid, in conn.execute("SELECT id FROM tasks")} - mapped.keys():
                raise ValueError("同一档案库中存在未登记的历史任务")
    return files, mapped


def prepare(root: Path, dest: Path) -> dict:
    """脱离原库完成会话清理、归属迁移与文件对账，遇活动任务停下以免重复运行。"""
    dest.mkdir(mode=0o700)
    (dest / "archives").mkdir()
    tasks = "tasks-v5.sqlite3"
    chat = "chat-v2.sqlite3"
    for name in (tasks, chat, "graph-checkpoints.sqlite3"):
        path = root / name
        if name.startswith("graph-") and not path.exists():
            continue
        checked(path, root)
        backup(path, dest / name)
    with closing(sqlite3.connect(dest / tasks)) as db:
        if not db.execute("SELECT 1 FROM account_meta WHERE personal_id IS NOT NULL").fetchone():
            raise ValueError("需要先完成账号设置")
        if (any(status in ACTIVE_STATUSES for status, in db.execute("SELECT status FROM worker_runs")) or
                any(json.loads(t)["status"] in ACTIVE_STATUSES for t, in db.execute("SELECT data FROM tasks")) or
                db.execute("SELECT 1 FROM quota_requests WHERE tokens IS NULL").fetchone()):
            raise ValueError("尚有运行中的任务或未结算额度")
        owners = dict(db.execute("SELECT task_id,source FROM task_owners"))
        if (set(t for t, in db.execute("SELECT id FROM tasks")) != {k for k,v in owners.items() if v == "live"} or
                db.execute("SELECT 1 FROM task_owners t LEFT JOIN accounts a ON a.id=t.uid "
                           "WHERE a.id IS NULL OR a.role<>'researcher'").fetchone()):
            raise ValueError("任务归属存在缺失")
        files, mapped = files_for(root, owners)
        db.execute("PRAGMA secure_delete=ON")
        with db:
            db.execute("DELETE FROM sessions")
            db.execute("DELETE FROM attempts")
            db.execute("UPDATE account_meta SET setup_hash=NULL,setup_until=NULL")
            db.execute("UPDATE accounts SET activation=NULL,activate_until=NULL")
            db.executemany("UPDATE task_owners SET source=? WHERE task_id=?", [(v,k) for k,v in mapped.items()])
        db.execute("VACUUM")
        accounts = db.execute("SELECT count(*) FROM accounts").fetchone()[0]
    with closing(sqlite3.connect(dest / chat)) as db:
        if db.execute("SELECT 1 FROM messages WHERE status='streaming'").fetchone():
            raise ValueError("请等助手回复结束")
        if any(t not in owners for t, in db.execute("SELECT task FROM conversations")):
            raise ValueError("存在无归属的助手会话")
        conversations, messages = (db.execute("SELECT count(*) FROM " + t).fetchone()[0]
                                   for t in ("conversations", "messages"))
    settings = root / "settings.json"
    if settings.is_file():
        checked(settings, root)
        values = json.loads(settings.read_text(encoding="utf-8"))
        (dest / settings.name).write_text(json.dumps({k: values[k] for k in DEFAULTS if k in values}), encoding="utf-8")
    for file in sorted(files):
        target = dest / file.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        if file.suffix == ".sqlite3":
            wal = file.with_name(file.name + "-wal")
            if wal.exists() and wal.stat().st_size:
                backup(file, target)
                continue
            with read_database(file, archived=True) as conn:
                if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise ValueError("档案库校验失败")
        shutil.copyfile(file, target)
        if digest(target) != digest(file):
            raise ValueError("原件复制后摘要不一致")
    return dict(accounts=accounts, tasks=len(owners), archives=len(mapped),
                materials=sum("materials" in file.relative_to(root).parts for file in files),
                conversations=conversations, messages=messages)


def private(item: tarfile.TarInfo) -> tarfile.TarInfo:
    """只生成容器专用账号能读写的普通目录和文件。"""
    if not (item.isfile() or item.isdir()):
        raise ValueError("迁移包不接受设备或链接")
    item.uid = item.gid = 10001
    item.uname = item.gname = ""
    item.mode = 0o700 if item.isdir() else 0o600
    return item


def pack(root: Path, output: Path) -> dict:
    """打包前后比较原目录快照，使用独占创建保留用户已有备份。"""
    root = root.resolve(strict=True)
    output = output.resolve()
    if output.is_relative_to(root) or output.exists():
        raise ValueError("请指定工作台外的新文件")
    with TemporaryDirectory(dir=output.parent) as folder:
        dest = Path(folder) / "data"
        with closing(sqlite3.connect((root / "tasks-v5.sqlite3").as_uri() + "?mode=ro", uri=True)) as live:
            version = live.execute("PRAGMA data_version").fetchone()
            counts = prepare(root, dest)
            if version != live.execute("PRAGMA data_version").fetchone():
                raise ValueError("迁移期间账号或任务发生变化，请重新打包")
        hashes = {p.relative_to(dest).as_posix(): digest(p) for p in sorted(dest.rglob("*")) if p.is_file()}
        manifest = Path(folder) / "manifest.json"
        manifest.write_text(json.dumps({"counts": counts, "files": hashes}), encoding="utf-8")
        bundle = Path(folder) / "snapshot.tar.gz"
        with tarfile.open(bundle, "w:gz", compresslevel=2) as tar:
            tar.add(dest, arcname="data", filter=private)
            tar.add(manifest, arcname=manifest.name, filter=private)
        with output.open("xb") as handle, bundle.open("rb") as archive:
            shutil.copyfileobj(archive, handle)
    return {**counts, "files": len(hashes), "bytes": output.stat().st_size, "sha256": digest(output)}


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(pack(args.root, args.output), ensure_ascii=False))
