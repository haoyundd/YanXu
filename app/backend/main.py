"""只监听本机的科研综述 API 与前端静态资源服务。"""

from __future__ import annotations

import asyncio
from hashlib import sha256
import json
import os
import re
import zipfile
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field

from .agent.deepseek import DeepSeekClient, ModelError
from .agent.runner import AgentRunner
from .skill_bridge import PROJECT_ROOT, SkillBridge
from .storage import Store, V5Store, atomic_json, read_json, redact
from .accounts import AccessError, Accounts, backup_before_upgrade, digest
from .account_routes import account_router, authorize, session_valid


VERSION = "0.1.0"
MAX_FILE = 25 * 1024 * 1024
MAX_TOTAL = 80 * 1024 * 1024


class SettingsInput(BaseModel):
    """只接受已定义设置，拒绝向模型接入层注入任意地址。"""
    model_config = ConfigDict(extra="forbid")
    model: str | None = None
    api_key: str | None = Field(default=None, repr=False)
    max_calls: int | None = None
    max_tokens: int | None = None
    max_seconds: int | None = None
    max_revisions: int | None = None


class RevisionInput(BaseModel):
    """用户修订意见是额外执行请求，不直接改变原文证据。"""
    model_config = ConfigDict(extra="forbid")
    instructions: str = Field(min_length=1, max_length=12000)
    proposal_id: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    expected_report_revision: int | None = Field(default=None, ge=1)
    chapter_id: str | None = Field(default=None, min_length=1, max_length=200)
    paragraph_id: str | None = Field(default=None, min_length=1, max_length=200)
    evidence_ids: list[str] = Field(default_factory=list, max_length=16)

    def proposal(self):
        """完整保留原手写修订入口。指定建议或范围时必须同时提供正文版本与去重编号。"""
        if not any((self.proposal_id, self.expected_report_revision, self.chapter_id,
                    self.paragraph_id, self.evidence_ids)):
            return None
        if not self.proposal_id or not self.expected_report_revision:
            raise ValueError("请刷新正文并重新确认修订范围")
        return {"proposal_id": self.proposal_id, "signature": sha256(self.model_dump_json().encode()).hexdigest(),
                "scope": {"chapter_id": self.chapter_id, "paragraph_id": self.paragraph_id,
                          "evidence_ids": list(dict.fromkeys(self.evidence_ids)),
                          "report_revision": self.expected_report_revision}}


class LayoutInput(BaseModel):
    """逐页确认与服务当前登记的 PDF 摘要绑定。"""
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    pdf_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    inspected_pages: list[int] = Field(min_length=1, max_length=2000)


def validate_file(path: Path) -> None:
    """核对实际文件头与压缩展开大小，防止伪扩展名和压缩炸弹。"""
    if path.suffix.lower() == ".pdf":
        with path.open("rb") as handle:
            if not handle.read(1024).lstrip().startswith(b"%PDF-"):
                raise ValueError("文件不是有效 PDF")
        return
    try:
        with zipfile.ZipFile(path) as archive:
            records = archive.infolist()
            if sum(item.file_size for item in records) > 150 * 1024 * 1024 or len(records) > 20000:
                raise ValueError("Office 文件展开后过大")
            expected = "word/document.xml" if path.suffix.lower() == ".docx" else "xl/workbook.xml"
            if expected not in archive.namelist():
                raise ValueError("文件内容与扩展名不符")
            if any(item.flag_bits & 1 for item in records):
                raise ValueError("暂不支持加密的 Office 文件")
    except zipfile.BadZipFile:
        raise ValueError("文件不是有效 Office 文档") from None


def create_app(data_root: Path | str | None = None, client_factory=DeepSeekClient, *,
               skill_version: int = 5, model_factory=None, archive_roots=None, chat_model_factory=None) -> FastAPI:
    """创建可测试的应用实例，不在导入模块时启动后台任务。"""
    v5 = skill_version == 5
    if v5:
        from .agent.research import ResearchRunner
        from .agent.worker import PersistentWorker
        from .research import ResearchService

        backup_before_upgrade(V5Store.data_root(data_root))
        store = V5Store(data_root)
        store.accounts = Accounts(store)
        bridge = ResearchService(store)
        runner = ResearchRunner(store, bridge, **({"model_factory": model_factory} if model_factory else {}))
        worker = PersistentWorker(store, runner.execute)
    else:
        store = Store(data_root)
        bridge = SkillBridge(store)
        runner = AgentRunner(store, bridge, client_factory)
        worker = None

    @asynccontextmanager
    async def lifespan(application):
        """服务退出前取消执行器，保留有效检查点以供恢复。"""
        try:
            if worker:
                chat.store.startup()
                await runner.startup()
                await worker.start()
            yield
        finally:
            if worker:
                chat.shutdown()
                await worker.shutdown()
            await runner.shutdown()

    version = "2.1.0" if v5 else VERSION
    application = FastAPI(title="研序科研综述工作台", version=version, lifespan=lifespan,
                          docs_url=None, redoc_url=None, openapi_url=None)
    application.state.store, application.state.bridge, application.state.runner = store, bridge, runner
    application.state.research = bridge if v5 else None
    if v5:
        from .archives import Catalog, default_archives
        from .chat.routes import chat_router
        from .chat.service import ChatService
        from .workspace import Workspace
        from .workspace_routes import workspace_router

        # 自定义数据目录（含离线测试、评测）默认与本机真实历史隔离。
        if archive_roots is None:
            archive_roots = default_archives(store, data_root is None and not os.environ.get("RESEARCH_APP_V5_DATA"))
        workspace = Workspace(Catalog(store, archive_roots), bridge)
        application.state.workspace = workspace
        application.state.accounts = store.accounts
        application.state.cookie_key = digest(str(store.root))[:12]
        application.include_router(account_router(store.accounts, workspace.catalog))
        application.include_router(workspace_router(workspace))
        chat = ChatService(workspace, chat_model_factory)
        application.state.chat = chat
        application.include_router(chat_router(chat))

    @application.middleware("http")
    async def local_boundary(request: Request, call_next):
        """校验 Host 与浏览器来源，防止恶意网页借本地服务使用凭据。"""
        host = request.headers.get("host", "").split(":")[0]
        if host not in {"127.0.0.1", "localhost", "testserver"}:
            return JSONResponse({"detail": "仅允许本机访问"}, status_code=403)
        # 回环监听仍可能被其他网页访问，因此同时检查 Host 与浏览器 Origin，约束本地凭据使用边界。
        origin = request.headers.get("origin")
        if origin:
            from urllib.parse import urlparse
            try:
                parsed = urlparse(origin)
                allowed = parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"} and parsed.port in {8765, 5173, request.url.port}
            except ValueError:
                allowed = False
            if not allowed:
                return JSONResponse({"detail": "请求来源不受信任"}, status_code=403)
        # 在 FastAPI 解析文件和表单之前拒绝未授权请求，防止上传、原件或事件流绕过登录。
        try:
            if v5:
                await asyncio.to_thread(authorize, request)
            response = await call_next(request)
        except AccessError as error:
            response = JSONResponse({"detail": error.detail}, status_code=error.status)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'"
        return response

    @application.exception_handler(AccessError)
    async def denied(request: Request, error: AccessError):
        """账号服务使用脱敏错误，原始令牌、提交表单不能出现在响应中。"""
        return JSONResponse({"detail": error.detail}, status_code=error.status)

    @application.exception_handler(ValueError)
    async def value_error(request: Request, error: ValueError):
        """展示可修正的业务错误，不返回内部堆栈。"""
        return JSONResponse({"detail": redact(str(error))}, status_code=422)

    @application.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError):
        """不回显验证失败的原始输入，尤其避免设置请求中的密钥泄漏。"""
        return JSONResponse({"detail": "请求字段格式不正确，请检查填写内容"}, status_code=422)

    @application.exception_handler(KeyError)
    async def missing_error(request: Request, error: KeyError):
        """任务或证据不存在时返回一致的查找错误。"""
        return JSONResponse({"detail": redact(str(error))}, status_code=404)

    @application.get("/api/health")
    def health():
        """健康检查不会调用模型。"""
        return {"status": "ok", "application": "research-console", "version": version,
                "skill_version": "5.0.0" if v5 else "4.2.1", "research_engine": "native" if v5 else "legacy",
                "workspace_version": 2 if v5 else None, "auth_version": 1 if v5 else None}

    @application.get("/api/settings")
    def settings():
        """设置接口只返回非敏感参数。"""
        settings = store.settings()
        if v5:
            from .storage import DEFAULTS
            return {**{key: settings[key] for key in DEFAULTS}, "max_tokens": DEFAULTS["max_tokens"],
                    "configured": settings["configured"] or model_factory is not None}
        return settings

    @application.put("/api/settings")
    def save_settings(values: SettingsInput):
        """保存当前用户本机设置，密钥单独用 DPAPI 加密。"""
        return store.save_settings(values.model_dump(exclude_none=True))

    @application.post("/api/settings/test")
    async def test_connection():
        """以极短调用检查模型连接，失败原因保持脱敏。"""
        if not store.api_key():
            raise ValueError("请先配置 DeepSeek API Key")
        try:
            async with client_factory(store.api_key(), model=store.settings()["model"]) as client:
                await client.test_connection()
            return {"ok": True, "message": "DeepSeek 连接成功", "model": store.settings()["model"]}
        except ModelError as error:
            return JSONResponse({"ok": False, "message": str(error)}, status_code=502)

    @application.get("/api/tasks")
    def tasks(request: Request):
        """列出本机已创建任务。"""
        owned = store.accounts.owned(request.state.who) if v5 else None
        return {"tasks": [t for t in store.list_tasks() if owned is None or owned.get(t["id"]) == "live"]}

    @application.post("/api/tasks")
    async def create_task(request: Request, title: str = Form(...), instructions: str = Form(""),
                          min_chars: int = Form(10000), max_tokens: int | None = Form(None),
                          requirements_file: str = Form(""), files: list[UploadFile] = File(...)):
        """分块接收材料；要求文件由用户显式指定，其他材料默认为参考来源。"""
        title = title.strip()
        if not title or len(title) > 200 or len(instructions) > 16000 or not 100 <= min_chars <= 100000:
            raise ValueError("请填写有效主题，正文目标应在 100 至 100000 汉字之间")
        if not 1 <= len(files) <= 30:
            raise ValueError("每次上传 1 至 30 份文件")
        names = []
        for upload in files:
            name = upload.filename or ""
            if not name or len(name) > 160 or any(c in name for c in '\\/:*?"<>|') or name.startswith(".") or name.casefold() == "_任务要求.docx".casefold():
                raise ValueError("文件名含保留名称或非法字符")
            if name.endswith((".", " ")) or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", name.split(".")[0]):
                raise ValueError("文件名使用了 Windows 保留名称")
            if Path(name).suffix.lower() not in {".docx", ".pdf", ".xlsx"}:
                raise ValueError("首版支持 DOCX、PDF 和 XLSX 材料")
            names.append(name)
        if len({n.casefold() for n in names}) != len(names):
            raise ValueError("上传文件不能重名")
        if requirements_file and requirements_file not in names:
            raise ValueError("指定的要求文件不在本次上传列表中")
        identity = {"owner": request.state.who.id, "budget": max_tokens} if v5 else {}
        task = store.create(title, instructions, min_chars, **identity)
        root, total = store.run_dir(task["id"]), 0
        try:
            # 逐块累计单文件与本次总量，在解析器接触内容前先完成格式和展开体积校验。
            for upload, name in zip(files, names):
                target, size = root / "materials" / name, 0
                with target.open("wb") as handle:
                    while chunk := await upload.read(1024 * 1024):
                        size, total = size + len(chunk), total + len(chunk)
                        if size > (60 * 1024 * 1024 if v5 else MAX_FILE) or total > MAX_TOTAL:
                            raise ValueError(f"单文件上限 {60 if v5 else 25}MB，总上传上限 80MB")
                        handle.write(chunk)
                if not size:
                    raise ValueError("文件为空")
                validate_file(target)
            await asyncio.to_thread(bridge.ingest, task["id"], requirements_file)
        except Exception as error:
            store.update(task["id"], status="failed", error=redact(str(error)))
            raise
        return store.get(task["id"])

    @application.get("/api/tasks/{run_id}")
    def task_detail(run_id: str):
        """返回实际材料、正文、审计和运行事件。"""
        store.get(run_id)
        return bridge.detail(run_id)

    @application.post("/api/tasks/{run_id}/start")
    @application.post("/api/tasks/{run_id}/resume")
    @application.post("/api/tasks/{run_id}/retry")
    async def start(run_id: str, request: Request):
        """启动和恢复共用执行器，保留累计预算与科研记录。"""
        if worker:
            store.get(run_id)
            if not bridge.initialized(run_id):
                raise ValueError("材料尚未完成解析")
            if not store.api_key() and model_factory is None:
                raise ValueError("请先配置 DeepSeek API Key")
            limits = ({key: value for key, value in store.settings().items() if key != "configured"}
                      if request.url.path.endswith("/retry") else None)
            result = store.enqueue(run_id, retry_limits=limits)
            worker.wake()
            return result
        return runner.start(run_id)

    @application.post("/api/tasks/{run_id}/pause")
    async def pause(run_id: str):
        """请求安全暂停，界面可区分暂停中与已暂停。"""
        if worker:
            return store.request_pause(run_id)
        return runner.pause(run_id)

    @application.post("/api/tasks/{run_id}/cancel")
    async def cancel(run_id: str):
        """中断等待并禁止迟到响应提交。"""
        if worker:
            return store.request_cancel(run_id)
        return await runner.cancel(run_id)

    @application.post("/api/tasks/{run_id}/revise")
    async def revise(run_id: str, values: RevisionInput):
        """修订意见保留在任务层，由执行器提交完整新稿并触发原有重审。"""
        task = store.get(run_id)
        if worker:
            def confirm():
                """先命中真实回执，再检查当前正文归属。确认、版本校验和入队在同一任务锁内。"""
                proposal = values.proposal()
                with bridge.lock(run_id):
                    if proposal:
                        with store.connect() as conn:
                            receipt = store.revision_receipt(conn, run_id, proposal)
                        if receipt:
                            return receipt
                    snap = workspace.snapshot(run_id, fresh=True)
                    if not snap.report:
                        raise ValueError("尚无已登记正文可修订")
                    if proposal:
                        scope = proposal["scope"]
                        if scope["report_revision"] != snap.report_revision:
                            raise ValueError("正文版本已更新，请在当前稿重新检查修订意见")
                        cid, pid = scope["chapter_id"], scope["paragraph_id"]
                        if pid:
                            if pid not in snap.paragraphs or cid and snap.paragraphs[pid][0] != cid:
                                raise ValueError("目标段落与当前章节不匹配")
                            scope["chapter_id"] = snap.paragraphs[pid][0]
                        if cid and cid not in {ch["chapter_id"] for ch in snap.report["chapters"]}:
                            raise ValueError("目标章节不属于当前报告")
                        for eid in scope["evidence_ids"]:
                            if eid not in snap.blocks or snap.blocks[eid]["role"] != "reference":
                                raise ValueError("只可选用当前任务的参考原文")
                            snap.source_path(snap.blocks[eid]["source_id"])
                        if not store.api_key() and model_factory is None:
                            raise ValueError("请先在设置中配置科研模型，修订将启动正式研究")
                    return store.enqueue(run_id, revision_request=values.instructions, proposal=proposal)

            result = await asyncio.to_thread(confirm)
            worker.wake()
            return result
        if task["status"] in {"running", "pausing"}:
            raise ValueError("请先暂停当前任务再提交修订意见")
        if not bridge.bundle(run_id).get("review_v4", {}).get("report"):
            raise ValueError("尚无已登记正文可修订")
        store.update(run_id, revision_request=values.instructions, revision_request_id=uuid.uuid4().hex, status="paused")
        store.event(run_id, "revision_requested", "已收到用户修订意见")
        return runner.start(run_id)

    @application.get("/api/tasks/{run_id}/events")
    async def events(run_id: str, request: Request, after: int = 0):
        """通过单调游标推送追加事件，网络重连不会重放全部运行。"""
        store.get(run_id)
        # EventSource 重连携带最后事件编号；从游标之后续传，避免断线后重复灌入整段历史。
        last = request.headers.get("last-event-id")
        cursor = int(last) if last and last.isdigit() else max(0, after)

        async def stream():
            """连接关闭即退出；空闲发送注释心跳避免中间层断开。"""
            nonlocal cursor
            yield "event: update\ndata: {}\n\n"
            while not await request.is_disconnected() and session_valid(request):
                batch = store.events(run_id, after=cursor)
                for event in batch:
                    cursor = event["id"]
                    yield f"id: {cursor}\nevent: update\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                if not batch:
                    yield ": keep-alive\n\n"
                await asyncio.sleep(2)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    @application.get("/api/tasks/{run_id}/evidence/{evidence_id:path}")
    def evidence(run_id: str, evidence_id: str):
        """证据详情始终回查原始来源版本。"""
        store.get(run_id)
        return bridge.evidence(run_id, evidence_id)

    @application.get("/api/tasks/{run_id}/source/{source_id}")
    def original(run_id: str, source_id: str):
        """只下载本任务已登记的材料，不接受任意文件路径。"""
        store.get(run_id)
        if v5:
            path = bridge.source_path(run_id, source_id)
            return FileResponse(path, filename=path.name)
        bridge.assert_sources(run_id)
        source = next((s for s in bridge.corpus(run_id)["sources"] if s["source_id"] == source_id), None)
        if not source:
            raise KeyError("来源不存在")
        path = Path(source["path"]).resolve()
        if not path.is_relative_to(store.run_dir(run_id) / "materials"):
            raise ValueError("来源超出本任务范围")
        return FileResponse(path, filename=source["name"])

    @application.post("/api/tasks/{run_id}/export")
    def export(run_id: str):
        """按内容检查选择终稿或审阅稿；导出不冒充全页版面验收。"""
        if store.get(run_id)["status"] in {"queued", "running", "pausing", "cancelling"}:
            raise ValueError("请先暂停任务再导出")
        if v5:
            gate = bridge.assess(run_id)
            review = not gate["content_passed"] or any(item["code"] == "serial_review" for item in gate.get("warnings", []))
            result = bridge.export_word(run_id, review)
            return {"ok": result.get("readback", {}).get("passed"), "kind": result.get("delivery_kind"),
                    "download_url": f"/api/tasks/{run_id}/download", "layout_verified": result.get("layout_verified", False)}
        gate = bridge.invoke("check", run_id)
        result = bridge.invoke("export" if gate["passed"] else "export-review", run_id)
        atomic_json(store.run_dir(run_id) / "delivery.json", result)
        return {"ok": result["passed"], "kind": result["delivery_kind"], "download_url": f"/api/tasks/{run_id}/download",
                "verification": result["word_readback"], "layout_verified": False}

    @application.get("/api/tasks/{run_id}/download")
    def download(run_id: str):
        """仅下载本任务的已生成 Word。"""
        store.get(run_id)
        if v5:
            path = bridge.delivery_path(run_id)
            filename = "科研综述_审阅稿.docx" if "review" in path.name else "科研综述.docx"
            return FileResponse(path, filename=filename,
                                media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        path = store.run_dir(run_id) / "report.docx"
        if not path.is_file():
            raise KeyError("尚未生成 Word，请先导出")
        result = read_json(store.run_dir(run_id) / "delivery.json", {})
        if not result.get("word_readback", {}).get("passed"):
            raise ValueError("Word 尚未通过回读检查，请重新导出")
        ledger = bridge.bundle(run_id).get("review_v4", {})
        # 先核对逻辑版本，再核对实际文件摘要：两者分别防止旧稿下载与导出后文件被改动。
        if result.get("content_hash") != ledger.get("content_hash") or result.get("citation_hash") != ledger.get("citation_hash"):
            raise ValueError("正文或引文已更新，请重新导出当前版本")
        import hashlib
        if hashlib.sha256(path.read_bytes()).hexdigest() != result.get("word_readback", {}).get("docx_sha256"):
            raise ValueError("Word 文件已变化，请重新导出")
        filename = "科研综述_审阅稿.docx" if result.get("delivery_kind") == "review" else "科研综述.docx"
        return FileResponse(path, filename=filename, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    @application.get("/api/tasks/{run_id}/history/{revision}")
    def history(run_id: str, revision: int):
        """历史版本只读，不回写当前正文。"""
        store.get(run_id)
        if v5:
            return bridge.history(run_id, revision)
        if not 1 <= revision <= 99999:
            raise ValueError("无效版本编号")
        path = store.run_dir(run_id) / "history" / f"{revision:04d}.json"
        if not path.exists():
            raise KeyError("版本不存在")
        return read_json(path)

    if worker:
        @application.post("/api/tasks/{run_id}/layout/render")
        async def layout_render(run_id: str):
            """按需真实渲染当前已交付 Word，渲染不占用模型预算。"""
            task = store.get(run_id)
            if task["status"] in {"queued", "running", "pausing", "cancelling"}:
                raise ValueError("请等待执行完成或暂停后再渲染版面")
            delivery = bridge.detail(run_id).get("delivery") or {}
            if not delivery.get("readback", {}).get("passed"):
                raise ValueError("请先生成并回读当前版本的 Word")
            revision = delivery["revision"]
            layout = await asyncio.to_thread(bridge.render_delivery, run_id, revision)
            store.event(run_id, "layout_rendered", "报告版面已渲染", revision=revision, pages=layout["pages"])
            return {**layout, "revision": revision, "layout_status": "rendered"}

        @application.get("/api/tasks/{run_id}/layout/{revision}")
        def layout_preview(run_id: str, revision: int):
            """展示待确认稿件的真实 PDF，不允许通过路径读取其它文件。"""
            return FileResponse(bridge.layout_path(run_id, revision), media_type="application/pdf")

        @application.post("/api/tasks/{run_id}/layout/confirm")
        def layout_confirm(run_id: str, values: LayoutInput):
            """将逐页确认绑定当前报告和 PDF，独立于科研执行状态。"""
            task = store.get(run_id)
            if task["status"] in {"queued", "running", "pausing", "cancelling"}:
                raise ValueError("请等待执行完成或暂停后再确认版面")
            result = bridge.verify_delivery(run_id, values.revision, values.inspected_pages,
                                            pdf_sha256=values.pdf_sha256)
            store.record_layout(run_id, accepted=result.get("final_acceptance", False))
            store.event(run_id, "layout_verified", "已登记逐页版面确认", revision=values.revision,
                        passed=result.get("layout_verified", False))
            return result

        @application.get("/api/tasks/{run_id}/trace")
        def trace(run_id: str, after: int = 0, limit: int = 200):
            """查询工作台实际记录的事件和运行，不回显原始材料。"""
            task = store.get(run_id)
            return {"task_id": task["task_id"], "runs": store.list_runs(run_id),
                    "events": store.events(run_id, after=max(after, 0), limit=min(max(limit, 1), 1000))}

        @application.get("/api/tasks/{task_id}/trace/usage")
        def trace_usage(task_id: str):
            """独立返回各次运行的阶段用量，翻阅事件明细时无需重复统计。"""
            return {"phase_usage": store.phase_usage(task_id)}

        @application.get("/api/tasks/{run_id}/trace/export")
        def trace_export(run_id: str):
            """按本次导出时的事件上界流式下载 NDJSON。"""
            store.get(run_id)
            latest = store.events(run_id, limit=1)
            stop = latest[0]["id"] if latest else 0

            def lines():
                """分页读事件以控制导出的内存占用。"""
                cursor = 0
                while cursor < stop:
                    rows = store.events(run_id, after=cursor)
                    if not rows:
                        break
                    for event in rows:
                        if event["id"] > stop:
                            return
                        yield json.dumps(event, ensure_ascii=False) + "\n"
                    cursor = rows[-1]["id"]
            return StreamingResponse(lines(), media_type="application/x-ndjson",
                                     headers={"Content-Disposition": 'attachment; filename="yanxu-trace.ndjson"'})

    frontend = PROJECT_ROOT / "app" / "frontend" / "dist"
    if (frontend / "assets").is_dir():
        application.mount("/assets", StaticFiles(directory=frontend / "assets"), name="assets")

    @application.get("/{path:path}")
    def frontend_page(path: str):
        """单页应用路由回退；未知 API 保持 404。"""
        if path.startswith("api/"):
            raise HTTPException(404, "接口不存在")
        if (frontend / "index.html").exists():
            return FileResponse(frontend / "index.html")
        return JSONResponse({"message": "后端已就绪，请先构建前端或运行前端开发服务"})

    return application
