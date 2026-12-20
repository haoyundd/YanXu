"""服务器首次启动前，使用只读挂载对迁移内容和应用实际可见范围进行验收。"""
from collections import Counter
from hashlib import file_digest
from io import BytesIO
import json
from pathlib import Path
import sys

from docx import Document

from app.backend.archives import ArchiveStore, Catalog, read_database
from app.backend.research import ResearchService
from app.backend.workspace import Workspace
from app.backend.workspace_routes import download_word


def check_files(root: Path, expected: dict) -> None:
    """拒绝缺件、多件、路径链接以及与出发端不符的文件。"""
    found = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("数据卷含有链接")
        if path.is_file():
            with path.open("rb") as stream:
                found[path.relative_to(root).as_posix()] = file_digest(stream, "sha256").hexdigest()
    if expected != found:
        raise ValueError("迁移清单与还原文件不符")
    for path in root.rglob("*.sqlite3"):
        with read_database(path, archived=True) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("数据库完整性检查失败")


def verify(root: Path, manifest: dict) -> dict:
    """按实际归属打开各任务的原件和已登记 Word，仅输出脱敏计数。"""
    check_files(root, manifest["files"])
    store = ArchiveStore(root / "tasks-v5.sqlite3")
    with store.connect() as db:
        owners = dict(db.execute("SELECT task_id,source FROM task_owners"))
        accounts = db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
        if (db.execute("SELECT 1 FROM sessions").fetchone() or
                db.execute("SELECT 1 FROM accounts WHERE activation IS NOT NULL").fetchone() or
                db.execute("SELECT 1 FROM account_meta WHERE setup_hash IS NOT NULL OR personal_id IS NULL").fetchone()):
            raise ValueError("首次设置或旧登录会话未清理")
    with read_database(root / "chat-v2.sqlite3", archived=True) as chat:
        conversations = chat.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        messages = chat.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    catalog = Catalog(store, [root / "archives"])
    desk = Workspace(catalog, ResearchService(store))
    tasks = catalog.tasks(owned=owners, refresh=True)
    if catalog.unavailable or {row["id"] for row in tasks} != set(owners):
        raise ValueError("工作台可见任务不完整")
    counts = dict(accounts=accounts, conversations=conversations, messages=messages,
                  tasks=len(tasks), archives=sum(t["readonly"] for t in tasks), materials=0)
    verified = Counter()
    for row in tasks:
        tid = row["id"]
        entry = catalog.entry(tid)
        materials = entry.folder / "materials"
        counts["materials"] += sum(p.is_file() for p in materials.rglob("*"))
        # 尚未解析或解析失败的任务保留原件，不虚构已登记的证据或报告。
        if not entry.legacy and not (entry.folder / "v5" / "run.sqlite3").exists():
            continue
        snapshot = desk.snapshot(tid)
        for sid in snapshot.sources:
            snapshot.source_path(sid)
            verified["registered_sources"] += 1
        verified["report_versions"] += len(snapshot.history)
        if snapshot.delivery:
            Document(BytesIO(download_word(snapshot, None).body))
            verified["word_files"] += 1
        if desk.with_review_handoff(row, snapshot).get("review_delivered"):
            verified["handoffs"] += 1
    if counts != manifest["counts"]:
        raise ValueError("还原后的账号、研究或对话计数不符")
    return {**counts, **verified, "files": len(manifest["files"])}


if __name__ == "__main__":
    print(json.dumps(verify(Path("/data"), json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))))
