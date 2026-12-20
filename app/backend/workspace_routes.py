"""只读科研工作区和首次执行之前的研究要求编辑。"""
from __future__ import annotations

import json
import sqlite3
from hashlib import sha256
from urllib.parse import quote

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .account_routes import session_valid
from .archives import read_database
from .research.run_store import RunStore
from .research.service import ResearchService, validate
from .storage import atomic_json, now
from .workspace import Snapshot, Workspace, select_fields


class Goal(BaseModel):
    """启动前允许调整研究目的和篇幅，保持已解析的材料与角色不变。"""
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    instructions: str = Field(max_length=16000)
    min_chars: int = Field(ge=100, le=100000)
    expected_revision: int = Field(ge=1)


def change_goal(workspace: Workspace, tid: str, goal: Goal):
    """队列和科研状态共用事务。已开始的任务不能改写首次研究要求。"""
    entry = workspace.catalog.entry(tid)
    if entry.readonly:
        raise ValueError("历史任务仅供回放")
    if not goal.title.strip():
        raise ValueError("请填写研究主题")
    store = entry.store
    run = RunStore(entry.folder / "v5")
    with workspace.bridge.lock(tid), store.connect() as conn:
        conn.execute("ATTACH DATABASE ? AS research", (str(run.path),))
        conn.execute("BEGIN IMMEDIATE")
        task = store._get_task(conn, tid)
        if task["status"] != "ready" or task.get("run_id") or not task["source_count"]:
            raise ValueError("只可在解析成功、首次启动之前修改要求")
        rev, raw = conn.execute("SELECT revision,body FROM research.state WHERE key=1").fetchone()
        state = json.loads(raw)
        if rev != goal.expected_revision or state.get("research") or state.get("report"):
            raise ValueError("任务已有更新，请刷新后再试")
        record = {**state["task"], "title": goal.title.strip(), "min_length": goal.min_chars,
                  "instructions": goal.instructions.strip() or "根据提供的参考材料形成有证据的科研综述。"}
        validate("task", record)
        state["task"] = record
        task.update(title=record["title"], instructions=record["instructions"],
                    min_chars=record["min_length"], updated_at=now())
        conn.execute("UPDATE research.state SET revision=?,body=? WHERE key=1",
                     (rev + 1, json.dumps(state, ensure_ascii=False)))
        conn.execute("INSERT INTO research.events(revision,time,kind,body) VALUES (?,?,?,?)",
                     (rev + 1, now(), "goal_changed", "{}"))
        store._save_task(conn, task)
        store._task_event(conn, task, "goal_changed", "已更新研究目标，尚未启动", {"revision": rev + 1})
        atomic_json(run.directory / "task.json", record)
        workspace.bridge._snapshots.pop(tid, None)
    return entry.present(task)


def checkpoint_drafts(snap: Snapshot):
    """只拆解已知的纯数据字段，不反序列化 LangGraph 对象，不用恢复器打开原始检查点。"""
    entry = snap.entry
    path = entry.store.root / "graph-checkpoints.sqlite3"
    empty = {"chapters": [], "changes": []}
    if entry.legacy or snap.historical or not path.is_file() or path.resolve() != path:
        return empty
    task = entry.store.get(entry.task_id)
    if not task.get("run_id"):
        return empty
    key = task["thread_id"] + ("-" + task["run_id"] if task.get("revision_request_id") else "") + "-native-1"
    try:
        import ormsgpack

        def unpack_data(code, data):
            """嵌套扩展只解出普通值，未知类型不执行导入或构造。"""
            return ormsgpack.unpackb(data, ext_hook=lambda *_: None, option=ormsgpack.OPT_NON_STR_KEYS)

        with read_database(path, archived=entry.readonly) as db:
            row = db.execute("SELECT checkpoint FROM checkpoints WHERE thread_id=? AND checkpoint_ns='' "
                             "ORDER BY checkpoint_id DESC LIMIT 1", (key,)).fetchone()
        if not row:
            return empty
        state = ormsgpack.unpackb(row[0], ext_hook=unpack_data,
                                 option=ormsgpack.OPT_NON_STR_KEYS)["channel_values"]
        packet = state.get("packet") or {}
        if (state.get("task_id") != entry.task_id or packet.get("kind") != "report"
                or packet.get("revision") != snap.revision):
            return empty
        chapters, changes = [], []
        for chapter in state.get("chapter_drafts") or []:
            cid = chapter["chapter_id"]
            if not isinstance(cid, str) or cid in chapters:
                continue
            chapters.append(cid)
            for p in chapter.get("paragraphs", []):
                pid = p["paragraph_id"]
                old_cid, old = snap.paragraphs.get(pid, (cid, {}))
                if old_cid == cid and old.get("text") != p.get("text") and isinstance(p["text"], str):
                    changes.append({"chapter_id": cid, "paragraph_id": pid, "before": old.get("text", ""),
                                    "after": p["text"]})
        return {"chapters": chapters, "changes": changes}
    except (sqlite3.Error, OSError, KeyError, ValueError, TypeError, AttributeError):
        return {**empty, "unavailable": True}


def download_word(snap: Snapshot, revision: int | None):
    """下载时重新校验文件字节与交付回执，旧页面不能静默下载后续修订。"""
    record = snap.delivery
    entry = snap.entry
    if not record or snap.historical:
        raise KeyError("这个版本没有可校验的 Word 文件")
    if revision is not None and revision != record.get("revision", snap.revision):
        raise ValueError("报告已更新，请刷新后下载")
    review = record.get("delivery_kind") == "review"
    if entry.legacy:
        path = entry.folder / "report.docx"
        digest = record["word_readback"]["docx_sha256"]
    else:
        if not review and (not record.get("delivered") or not snap.checks.get("content_passed")):
            raise ValueError("交付检查尚未通过")
        path = ResearchService(entry.store)._delivery_file(entry.task_id, snap.revision, review)
        digest = record["docx_sha256"]
    if path.resolve() != path or not path.is_file():
        raise KeyError("交付文件不可用")
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError("Word 与登记的摘要不一致")
    name = ("审阅稿" if review else "研究报告") + f"-{snap.revision}.docx"
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name)})


def export_trace(request: Request, store, tid: str) -> StreamingResponse:
    """两个导出入口共用同一个快照上界，每次读取下一页之前重新核对会话。"""
    latest = store.events(tid, limit=1)
    stop = latest[0]["id"] if latest else 0

    def lines():
        cursor = 0
        while cursor < stop and session_valid(request):
            rows = store.events(tid, after=cursor, limit=100)
            if not rows:
                return
            for event in rows:
                if event["id"] > stop:
                    return
                yield json.dumps(event, ensure_ascii=False) + "\n"
            cursor = rows[-1]["id"]
    return StreamingResponse(lines(), media_type="application/x-ndjson",
                             headers={"Content-Disposition": 'attachment; filename="yanxu-trace.ndjson"'})


def workspace_router(workspace: Workspace) -> APIRouter:
    """列表仅送任务摘要，读取报告与工具页时再加载对应数据。"""
    router = APIRouter(prefix="/api/workspace")
    catalog = workspace.catalog

    @router.get("")
    def listing(request: Request, refresh: bool = False):
        """先按已登记来源过滤，再读取交付信息。全局无效档案数不向研究者公开。"""
        owned = catalog.store.accounts.owned(request.state.who)
        tasks = [workspace.with_review_handoff(t) for t in catalog.tasks(refresh=refresh, owned=owned)]
        return {"tasks": tasks, "unavailable": max(0, len(owned) - len(tasks))}

    @router.get("/{tid}")
    def overview(tid: str, version: int | None = None):
        view = workspace.snapshot(tid, version)
        result = view.public()
        result["task"] = workspace.with_review_handoff(result["task"], view)
        return result

    @router.put("/{tid}/goal")
    def goal(tid: str, values: Goal):
        return change_goal(workspace, tid, values)

    @router.get("/{tid}/report")
    def report(tid: str, version: int | None = None):
        v = workspace.snapshot(tid, version)
        return {"report": v.report, "report_revision": v.report_revision, "revision": v.revision,
                "locations": {i: select_fields(b, "source_id", "source_name", "location")
                              for i, b in v.blocks.items()}}

    @router.get("/{tid}/audit")
    def audit(tid: str, version: int | None = None):
        v = workspace.snapshot(tid, version)
        return {"revision": v.revision, "report_revision": v.report_revision,
                "audits": v.state.get("audits", {}), "checks": v.checks}

    @router.get("/{tid}/graph")
    def graph(tid: str, version: int | None = None):
        v = workspace.snapshot(tid, version)
        return {**v.graph, "revision": v.revision, "report_revision": v.report_revision}

    @router.get("/{tid}/drafts")
    def drafts(tid: str):
        return checkpoint_drafts(workspace.snapshot(tid))

    @router.get("/{tid}/materials/{sid}")
    def materials(tid: str, sid: str, version: int | None = None, q: str = Query("", max_length=150),
                  offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)):
        """仅在选中来源内分页查看或搜索。先校验原件，避免返回被替换前的内容。"""
        v = workspace.snapshot(tid, version)
        v.source_path(sid)
        blocks = v.sources[sid]["blocks"]
        if q.strip():
            blocks = [b for b in blocks if q.casefold().strip() in b["text"].casefold()]
        return {"count": len(blocks), "offset": offset, "blocks": [
            select_fields(b, "block_id", "location", "text", "source_id", "source_name")
            for b in blocks[offset:offset + limit]]}

    @router.get("/{tid}/evidence/{eid:path}")
    def evidence(tid: str, eid: str, version: int | None = None):
        return workspace.snapshot(tid, version).evidence(eid)

    @router.get("/{tid}/source/{sid}")
    def source(tid: str, sid: str, version: int | None = None):
        file = workspace.snapshot(tid, version).source_path(sid)
        return FileResponse(file, filename=file.name)

    @router.get("/{tid}/download")
    def download(tid: str, revision: int | None = None):
        with workspace.bridge.lock(tid):
            return download_word(workspace.snapshot(tid, fresh=True), revision)

    @router.get("/{tid}/trace")
    def trace(tid: str, after: int | None = None, limit: int = Query(200, ge=1, le=1000)):
        entry = catalog.entry(tid)
        return {"task_id": tid, "runs": [] if entry.legacy else entry.store.list_runs(tid),
                "events": entry.store.events(tid, after=after, limit=limit)}

    @router.get("/{tid}/trace/usage")
    def usage(tid: str):
        entry = catalog.entry(tid)
        return {"phase_usage": [] if entry.legacy else entry.store.phase_usage(tid)}

    @router.get("/{tid}/trace/export")
    def export(tid: str, request: Request):
        """复用任务已脱敏的事件存储，冻结分页上界，不加入聊天或原件。"""
        return export_trace(request, catalog.entry(tid).store, tid)

    return router
