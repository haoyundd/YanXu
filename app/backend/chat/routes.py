"""任务内会话、流式回答和单次停止接口。"""
import asyncio

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from .context import Question
from .service import ChatService
from .storage import encode
from ..account_routes import session_valid


def chat_router(service: ChatService):
    """查询与对话可以使用只读档案，聊天记录永远保存在当前工作台。"""
    router = APIRouter(prefix="/api/tasks/{tid}")

    @router.get("/conversations")
    def sessions(tid: str):
        entry = service.workspace.catalog.entry(tid)
        return {"conversations": service.store.list(tid), "usage": service.store.usage(tid),
                "model_available": not entry.readonly and (bool(service.factory) or service.live.settings()["configured"])}

    @router.post("/conversations")
    def new_session(tid: str):
        service.workspace.catalog.entry(tid)
        return service.store.create(tid)

    @router.get("/conversations/{cid}/messages")
    def history(tid: str, cid: str, before: int | None = Query(None, ge=1, le=2**63-1),
                limit: int = Query(40, ge=1, le=100)):
        """修订是否已入队以科研库为准，网络断开后重新打开对话也能看见回执。"""
        entry = service.workspace.catalog.entry(tid)
        page = service.store.messages(tid, cid, before, limit)
        if not entry.readonly:
            proposals = [m["proposal"] for m in page["messages"] if m.get("proposal")]
            receipts = service.live.revision_receipts(tid, [p["proposal_id"] for p in proposals])
            for proposal in proposals:
                receipt = receipts.get(proposal["proposal_id"])
                if receipt and receipt["report_revision"] == proposal["expected_report_revision"]:
                    proposal["receipt"] = receipt
        return page

    @router.delete("/conversations/{cid}")
    def clear(tid: str, cid: str):
        service.workspace.catalog.entry(tid)
        service.store.delete(tid, cid)
        return {"deleted": cid}

    @router.post("/chat/stream")
    async def ask(tid: str, question: Question, request: Request):
        turn = await asyncio.to_thread(service.prepare, tid, question)
        service.begin(turn)

        async def events():
            """登出后停止本轮助手推送和等待中的解读，后台研究由独立队列继续执行。"""
            async def watch():
                while True:
                    await asyncio.sleep(1)
                    if not session_valid(request):
                        if turn.rid in service.running:
                            service.cancel(tid, turn.rid)
                        return
            watcher = asyncio.create_task(watch())
            try:
                async for event in service.stream(turn):
                    if not session_valid(request):
                        turn.stop.set()
                        continue
                    yield encode(event) + "\n"
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
        return StreamingResponse(events(), media_type="application/x-ndjson",
                                 headers={"X-Accel-Buffering": "no"})

    @router.post("/chat/{rid}/stop")
    async def stop(tid: str, rid: str):
        return service.cancel(tid, rid)

    @router.post("/chat/{rid}/dismiss")
    def dismiss(tid: str, rid: str):
        """只取消聊天建议。若另一页面已提交，仍返回实际科研回执，不误报撤回。"""
        entry = service.workspace.catalog.entry(tid)
        pid = service.store.dismiss(tid, rid)
        receipt = None if entry.readonly else service.live.revision_receipts(tid, [pid]).get(pid)
        return {"dismissed": not receipt, "receipt": receipt}

    return router
