"""让 Deep Agents 执行工作包，由领域图负责审阅和交付状态。"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import hashlib
import json
import random
import re
from math import ceil
from contextlib import AsyncExitStack
from time import monotonic
from typing import TypedDict

from deepagents import (
    FilesystemPermission, GeneralPurposeSubagentProfile, HarnessProfile,
    create_deep_agent, register_harness_profile,
)
from langchain.agents.middleware import AgentMiddleware, TodoListMiddleware
from langchain.agents.structured_output import ToolStrategy
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langchain_core.tools import ToolException, tool
from langchain_deepseek import ChatDeepSeek
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from langsmith import tracing_context

from ..research.materials import source_position
from ..quota import QuotaStop
from ..research.source_requirements import CitationLabels, SourceGap, chapter_citation_gaps, chapter_source_rules
from ..research.topics import topic_questions, validate_plan
from .briefs import (MaterialIds, editable_paragraph, finish_topic, lookup_allowance, model_data, needs_topics,
                     select_reading, start_topics, topic_scope)
from .prompts import agent_prompt, expert_prompt
from .results import MissingResult, checked_result, offset_review, review_prefix
from .revision import compact_feedback, merge_manual, paragraph_brief, revision_batches, scope_manual, scope_revision


AUDIT_KINDS = {"forward", "reverse", "global"}
RESULT_TYPES = {"research": "research", "report": "reportResult", "forward": "forward",
                "reverse": "reverse", "global": "reverse"}
EVIDENCE_TURNS = {"research": 9, "report": 5, "forward": 3, "reverse": 5, "global": 4}
EXPERTS = {"research-expert", "writing-expert"}
MAX_OUTPUT = 16000

# 通用专家和执行工具不属于科研权限范围；按任务显式构造专业专家。
register_harness_profile("deepseek", HarnessProfile(
    general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
    tool_description_overrides={
        "task": "只委派已注册的研究或写作专家。给出独立问题、材料范围与期望结果，要求返回可核查证据编号。"
                "专家不共享当前对话，主 Agent 负责核对并登记。"},
    excluded_tools=frozenset({"execute", "delete", "write_file", "edit_file", "ls", "read_file", "glob", "grep"}),
))


class BudgetStop(Exception):
    """已达到模型调用、Token 或任务时长上限。"""


class ControlStop(Exception):
    """在模型和科研工具之间发现暂停或取消请求。"""


class AnchorError(ValueError):
    """模型选择的原文范围无法绑定到该任务材料。"""

    code = "anchor_invalid"


class ResearchState(TypedDict, total=False):
    """领域图只持有重放必需的工作包和状态。"""

    task_id: str
    packet: dict | None
    route: str
    outcome: str
    details: dict
    manual_request: str | None
    repair_actions: list[dict]
    chapter_drafts: list[dict]
    research_progress: dict | None
    audit_drafts: list[dict]
    review_group_size: int


class WorkPacketBound(AgentMiddleware):
    """在取证轮数用尽后收口，让结构化提交工具处理本包的已有证据。"""

    def __init__(self, turns: int, *, structured: bool = True, allowed: frozenset[str] | None = None,
                 expert: str | None = None):
        """基于图中已保存的消息计数，恢复时沿用上一轮计数。"""
        self.turns = turns
        self.structured = structured
        self.allowed = allowed
        self.expert = expert

    async def awrap_model_call(self, request, handler):
        """限制可选工具，保留 SDK 的结构化输出或专家的普通总结。"""
        used = sum(isinstance(message, AIMessage) for message in request.state["messages"])
        if used >= self.turns + 4:
            raise MissingResult("取证后仍未提交结构化成果")
        if self.allowed is not None and used < self.turns:
            # 框架默认工具也要按角色收口。结构化结果工具由 ToolStrategy 单独绑定。
            request = request.override(tools=[t for t in request.tools if getattr(t, "name", None) in self.allowed])
        if used >= self.turns:
            prompt = request.system_message.content if request.system_message else ""
            end = "\n本工作包取证阶段已结束。请使用已找到的依据完成提交，缺证结论如实标明。"
            if isinstance(prompt, str):
                request = request.override(system_message=SystemMessage(content=prompt + end), tools=[])
            else:
                request = request.override(tools=[])
        return await handler(request)

    async def awrap_tool_call(self, request, handler):
        """工具目录收口后同步约束执行器，避免历史消息里的工具名仍被执行。"""
        used = sum(isinstance(message, AIMessage) for message in request.state["messages"])
        if used > self.turns or (self.allowed is not None and request.tool_call["name"] not in self.allowed):
            instruction = "提交 YanxuWorkResult" if self.structured else "用普通文字汇总发现与来源"
            return ToolMessage(content=f"本工作包取证已经完成。请用已有证据立即{instruction}，勿再调用读取工具。",
                               tool_call_id=request.tool_call["id"], name=request.tool_call["name"], status="error")
        # 工具参数属于模型输出。错误名称在执行前交回模型纠正，避免回调抛错使整项研究中断。
        call = request.tool_call
        if call["name"] == "task" and (not self.expert or call["args"].get("subagent_type") != self.expert):
            hint = f"本工作包只能委派 subagent_type={self.expert}。" if self.expert else "本工作包不提供委派。"
            return ToolMessage(content=hint + "也可自行读取资料，结论限于已核实的证据。",
                               tool_call_id=call["id"], name=call["name"], status="error")
        return await handler(request)


class ResearchChatDeepSeek(ChatDeepSeek):
    """在取证结束时明确选择结果工具，保持正常取证时的并行能力。"""

    def bind_tools(self, tools, **kwargs):
        """修正 ToolStrategy 的 any 选择，避免模型继续调用历史中的已隐藏工具。"""
        names = [item.get("function", {}).get("name", item.get("name")) if isinstance(item, dict)
                 else getattr(item, "name", None) for item in tools]
        if names == ["YanxuWorkResult"]:
            # DeepSeek 正式支持指定函数。仅在宿主收口为单一结果工具时采用。
            # https://api-docs.deepseek.com/api/create-chat-completion/
            kwargs.update(tool_choice={"type": "function", "function": {"name": "YanxuWorkResult"}},
                          parallel_tool_calls=False)
        return super().bind_tools(tools, **kwargs)


def create_deepseek_model(key: str, settings: dict) -> BaseChatModel:
    """固定 DeepSeek 官方入口并使用已选定的非思考工具模式。"""
    return ResearchChatDeepSeek(api_key=key, model=settings["model"], base_url="https://api.deepseek.com/v1",
                        extra_body={"thinking": {"type": "disabled"}}, max_retries=0,
                        max_tokens=MAX_OUTPUT, timeout=90)


def temporary_error(error: Exception) -> bool:
    """只对服务端暂时故障、连接或限流错误重试。"""
    status = getattr(error, "status_code", None)
    return (isinstance(error, (TimeoutError, ConnectionError)) or
            status in {408, 429, 500, 502, 503, 504} or
            type(error).__name__ in {"APITimeoutError", "APIConnectionError", "ModelTimeoutError",
                                     "ModelRateLimitError", "ModelConnectionError", "ModelServerError"})


class RunMeter(AsyncCallbackHandler):
    """用框架回调统一计量主 Agent、压缩请求与子 Agent 的模型支出。"""

    raise_error = True

    def __init__(self, store, task_id: str, settings: dict, *, name: str, started: float, elapsed: float,
                 ids: MaterialIds | None = None):
        """保存执行配置，SQLite 里的使用量跨工作包、恢复和服务重启累加。"""
        self.store = store
        self.task_id = task_id
        self.settings = settings
        self.name = name
        self.started = started
        self.elapsed = elapsed
        self.ids = ids or MaterialIds([])
        self.model_calls = {}
        self.unconfirmed_call = False
        self.tools = {}

    def guard(self) -> dict:
        """在调用前核对控制状态和累计执行时间。"""
        task = self.store.get(self.task_id)
        if task["status"] != "running":
            raise ControlStop()
        if self.settings["max_seconds"] is not None and self.elapsed + monotonic() - self.started >= self.settings["max_seconds"]:
            raise BudgetStop("运行时间已用完")
        return task

    async def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None, **kwargs):
        """用 UTF-8 字节数保守估算本轮输入，并先持久登记预留额度。"""
        task = self.guard()
        usage = task["usage"]
        payload = kwargs.get("invocation_params", {})
        input_bytes = sum(len(json.dumps(item.model_dump(mode="json"), ensure_ascii=False).encode())
                          for group in messages for item in group)
        schema_bytes = len(json.dumps(payload.get("tools", []), default=str).encode())
        reserved = input_bytes + schema_bytes + int(payload.get("max_tokens") or MAX_OUTPUT) + 512
        reserved_before = int(usage.get("reserved_tokens", 0))
        if usage["calls"] >= self.settings["max_calls"]:
            raise BudgetStop("模型调用次数已用完")
        duration = self.elapsed + monotonic() - self.started
        if getattr(self.store, "accounts", None) is not None:
            # 所有专家和主模型从同一事务读取任务及账号最新用量，不能用回调开始时的旧快照覆盖。
            self.store.accounts.quota.reserve(self.task_id, str(run_id), "research", reserved, duration=duration)
        else:
            if (self.settings["max_tokens"] is not None
                    and usage["tokens"] + reserved_before + reserved > self.settings["max_tokens"]):
                raise BudgetStop("剩余 Token 无法覆盖一次模型调用的上限")
            self.store.update(self.task_id, usage={**usage, "calls": usage["calls"] + 1,
                                                   "reserved_tokens": reserved_before + reserved},
                              active_seconds=duration)
        self.model_calls[run_id] = (monotonic(), parent_run_id, reserved)
        self.store.event(self.task_id, "model_start", "模型开始执行", agent=self.name,
                         span_id=str(run_id), parent_span_id=str(parent_run_id) if parent_run_id else None)

    def settle(self, run_id, *, tokens: int | None, error: str | None = None) -> None:
        """只在获得真实回执时释放预留；异常断开保留未知用量。"""
        if run_id not in self.model_calls:
            return
        started, parent, reserved = self.model_calls.pop(run_id)
        if getattr(self.store, "accounts", None) is not None:
            self.store.accounts.quota.settle(str(run_id), tokens)
            if error and tokens is None:
                # 请求已经发出，网络中断不能证明供应商未计费。预留保留到真实回执到达。
                self.unconfirmed_call = True
        elif tokens is not None:
            usage = self.store.get(self.task_id)["usage"]
            self.store.update(self.task_id, usage={**usage, "tokens": usage["tokens"] + tokens,
                                                   "reserved_tokens": max(0, usage.get("reserved_tokens", 0) - reserved)})
        self.store.event(self.task_id, "model_error" if error else "model_end",
                         "模型调用异常" if error else "模型已返回", agent=self.name,
                         span_id=str(run_id), parent_span_id=str(parent) if parent else None,
                         duration_ms=round((monotonic() - started) * 1000), tokens=tokens, error_type=error)

    async def on_llm_end(self, response, *, run_id, **kwargs):
        """读取 LangChain 统一用量回执，累计真实 Token。"""
        values = [getattr(getattr(item, "message", None), "usage_metadata", None)
                  for group in response.generations for item in group]
        totals = [value.get("total_tokens") for value in values if value]
        tokens = sum(totals) if totals and all(type(t) is int and t >= 0 for t in totals) else None
        self.settle(run_id, tokens=tokens)

    async def on_llm_error(self, error, *, run_id, **kwargs):
        """记录异常类别，隐藏模型原始响应和参数。"""
        self.settle(run_id, tokens=None, error=type(error).__name__)

    async def on_tool_start(self, serialized, input_str, *, run_id, parent_run_id=None, inputs=None,
                            name=None, **kwargs):
        """记录工具与专家名称，保留结构化待办所需的有限文本。"""
        self.guard()
        tool_name = name or (serialized or {}).get("name") or "tool"
        data = inputs or {}
        expert = data.get("subagent_type", data.get("name")) if tool_name == "task" else None
        if tool_name == "task" and expert not in EXPERTS:
            raise ToolException("仅允许调用已注册的科研专家")
        # 工具调用使用短编号，时间线与原文回查接口仍使用同一份正式证据 ID。
        summary = {key: data[key] for key in ("offset", "limit") if isinstance(data.get(key), int)}
        for key, identifier in (("source_id", data.get("source_id")),
                                ("evidence", data.get("evidence_id") or data.get("evidence"))):
            if isinstance(identifier, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", identifier):
                summary[key] = self.ids.resolve(identifier)
        if tool_name == "write_todos":
            summary["todos"] = [{"content": str(item.get("content", ""))[:300], "status": item["status"]}
                                for item in data.get("todos", [])[:20]
                                if isinstance(item, dict) and item.get("status") in {"pending", "in_progress", "completed"}]
        self.tools[run_id] = (tool_name, parent_run_id, monotonic(), expert)
        self.store.event(self.task_id, "delegated" if expert else "tool_start", "工具开始执行",
                         agent=self.name, expert=expert, name=tool_name, summary=summary,
                         span_id=str(run_id), parent_span_id=str(parent_run_id) if parent_run_id else None)

    def finish_tool(self, run_id, error: str | None = None) -> None:
        """按跨度 ID 回填执行耗时和结果类别。"""
        if run_id not in self.tools:
            return
        tool_name, parent, started, expert = self.tools.pop(run_id)
        self.store.event(self.task_id, "tool_error" if error else "tool_end", "工具执行异常" if error else "工具已返回",
                         agent=self.name, expert=expert, name=tool_name, error_type=error,
                         span_id=str(run_id), parent_span_id=str(parent) if parent else None,
                         duration_ms=round((monotonic() - started) * 1000))

    async def on_tool_end(self, output, *, run_id, **kwargs):
        """工具结果正文留在检查点和业务产物，时间线只记录执行状态。"""
        self.finish_tool(run_id, "ToolError" if getattr(output, "status", None) == "error" else None)

    async def on_tool_error(self, error, *, run_id, **kwargs):
        """把工具异常归一化为可追踪类别。"""
        self.finish_tool(run_id, type(error).__name__)


class ResearchRunner:
    """组合科研规划、取证写作、独立审阅及应用内交付。"""

    def __init__(self, store, bridge, model_factory=create_deepseek_model):
        """保存原生科研服务与模型依赖，任务数据继续使用原有契约。"""
        self.store, self.bridge, self.model_factory = store, bridge, model_factory
        self.exit_stack = AsyncExitStack()
        self.saver = None
        self.graph = None
        self.timing = {}

    async def startup(self) -> None:
        """加载应用契约并构建领域图，不安装或读取 Skill 目录。"""
        from ..research.contracts import schema

        self.definitions = schema()["$defs"]
        self.saver = await self.exit_stack.enter_async_context(
            AsyncSqliteSaver.from_conn_string(str(self.store.root / "graph-checkpoints.sqlite3")))
        graph = StateGraph(ResearchState)
        graph.add_node("select_work", self.select_work)
        graph.add_node("execute_packet", self.execute_packet)
        graph.add_node("plan_research", self.execute_packet)
        graph.add_node("write_report", self.execute_packet)
        graph.add_node("independent_review", self.execute_packet)
        graph.add_node("repair", self.repair)
        graph.add_node("deliver", self.deliver)
        graph.add_edge(START, "select_work")
        graph.add_conditional_edges("select_work", self.next_node,
                                    ["execute_packet", "plan_research", "write_report", "independent_review", "repair", "deliver"])
        graph.add_edge("repair", "write_report")
        for name in ("execute_packet", "plan_research", "write_report", "independent_review"):
            # execute_packet 节点保留用于恢复迁移前检查点，新任务显示具体科研阶段。
            graph.add_conditional_edges(name, self.after_packet, ["select_work", "plan_research", "write_report", "independent_review"])
        graph.add_edge("deliver", END)
        self.graph = graph.compile(checkpointer=self.saver)

    async def shutdown(self) -> None:
        """Worker 停止后关闭图检查点连接。"""
        await self.exit_stack.aclose()

    def next_node(self, state: ResearchState) -> str:
        """根据科研成果依赖选择下一执行节点。"""
        return state["route"]

    def after_packet(self, state: ResearchState) -> str:
        """长报告每章单独保存检查点，完整登记后领取下一科研对象。"""
        if not state.get("packet"):
            return "select_work"
        if state["packet"]["kind"] == "research":
            return "plan_research"
        return "independent_review" if state["packet"]["kind"] in AUDIT_KINDS else "write_report"

    async def repair(self, state: ResearchState) -> dict:
        """把审阅问题转成具体修复动作，交给作者选择证据与修改句段。"""
        packet, task_id = state["packet"], state["task_id"]
        issues = packet["data"].get("issues", [])
        if state.get("manual_request"):
            scope = self.store.get(task_id).get("revision_scope")
            if scope and scope["chapter_id"]:
                allowed = {scope["paragraph_id"]} if scope["paragraph_id"] else {
                    scope["chapter_id"], *(p["paragraph_id"] for c in packet["data"]["current_report"]["chapters"]
                                           if c["chapter_id"] == scope["chapter_id"] for p in c["paragraphs"])}
                issues = [issue for issue in issues if issue.get("target") in allowed]
        actions = []
        for issue in issues:
            code = issue["code"]
            action = ("rewrite" if issue.get("detail", {}).get("code") == "numeric_bound_mismatch" else
                      "recalculate" if code.startswith("numeric_") else
                      "retrieve" if code in {"semantic_insufficient", "semantic_unsupported", "required_sources"} else
                      "review_coverage" if code in {"reverse_issue", "global_issue", "unreviewed_citation"} else "rewrite")
            # 同一主张可能同时缺少限定和数值定位。这里只路由问题，依据在写作时按主张读取一次。
            actions.append({**issue, "action": action})
        self.store.event(task_id, "repair_routed", "已按问题类型安排定点修复",
                         summary={"actions": [{"action": item["action"], "target": item.get("target"),
                                               "code": item["code"]} for item in actions]})
        return {"repair_actions": actions}

    async def select_work(self, state: ResearchState) -> dict:
        """从已登记成果恢复执行点，待审对象优先于交付。"""
        task_id = state["task_id"]
        task = self.store.get(task_id)
        if task["status"] != "running":
            raise ControlStop()
        status = await asyncio.to_thread(self.bridge.status, task_id)
        kind = status["kind"]
        manual = task.get("revision_request_id")
        scope = task.get("revision_scope")
        needs_manual = manual and manual != task.get("manual_consumed") and (
            kind in {"delivery", "revision"} or scope and kind in AUDIT_KINDS)
        if scope and needs_manual:
            identity, _ = await asyncio.to_thread(self.bridge.report_identity, task_id)
            if identity != scope["report_revision"]:
                raise BudgetStop("正文已变化，修订未执行，请基于当前版本重新提出建议")
        if scope and scope.get("chapter_id") and manual == task.get("manual_consumed") and kind == "revision":
            # 局部改稿后仍照常独立审阅。剩余问题交给用户决定，不能隐式扩大改写范围。
            self.store.event(task_id, "scope_review", "局部修订后仍有待处理事项，保留审阅稿")
            return {"route": "deliver", "packet": None}
        if needs_manual:
            await asyncio.to_thread(self.bridge.authorize_revision, task_id, manual)
            status = await asyncio.to_thread(self.bridge.status, task_id)
        if kind == "delivery" and not needs_manual:
            return {"route": "deliver", "packet": None}
        selected = "report" if needs_manual else None
        target, audit_fix = None, False
        if kind == "revision" and not needs_manual:
            problems = status.get("problems", [])
            # 审阅漏填和定位错误属于审阅补正，重审当前段落即可，无需作者改写正文。
            formatting = {"numeric_binding_missing", "numeric_binding_invalid", "invalid_span", "partial_quantity",
                          "invalid_spec", "input_count"}
            candidates = [item for item in problems if item["code"] in {"unreviewed_citation", "analysis_basis_missing"}
                          or item.get("check_selection") or
                          item["code"].startswith("numeric_") and item.get("detail", {}).get("code") in formatting]
            # 同段已经需要作者改写时，旧段补审会在正文修改后立即失效，留到新稿一次完成。
            rewrites = {p.get("target") for p in problems if p not in candidates}
            attempts = dict(task.get("audit_repair_attempts", {}))
            for item in candidates:
                if item["target"] in rewrites:
                    continue
                key = f"{item['target']}:{status['report_revisions']}"
                if attempts.get(key, 0) < 1:
                    selected, target, audit_fix = "forward", item["target"], True
                    attempts[key] = attempts.get(key, 0) + 1
                    self.store.update(task_id, audit_repair_attempts=attempts)
                    break
        revision_limit = max(status.get("max_revisions", 3), task["run_settings"]["max_revisions"])
        if not audit_fix and (kind == "revision" or needs_manual) and status["report_revisions"] >= revision_limit:
            raise BudgetStop("正文修订轮次已用完")
        packet = await asyncio.to_thread(self.bridge.packet, task_id, kind=selected, target=target)
        if audit_fix:
            requests = [p for p in candidates if p["target"] == target]
            missing = {p.get("start") for p in requests if p["code"] == "unreviewed_citation"}
            indexes = [i for i, c in enumerate(packet["data"]["paragraph"]["citations"], 1) if c["start"] in missing]
            codes = sorted({p.get("detail", {}).get("code", p["code"]) for p in requests})
            # 复审者只看到待核原句和未定位的量值，不带上次的审阅结论、理由或作者判断。
            quotes = {c["claim_id"]: c["quote"] for c in await self.revision_feedback(task_id, requests)}
            focus = [{"quote": text, "quantities": list(dict.fromkeys(
                p["detail"]["message"] for p in requests if p.get("claim_id") == cid
                and p.get("detail", {}).get("code") == "numeric_binding_missing"))}
                for cid, text in quotes.items()]
            packet["data"]["audit_repair"] = {"check_citations": indexes, "fields": codes,
                "focus": focus,
                "instruction": "独立核对本段。补全指定引文、量值、分析依据和限定词的位置。缺证时请如实指出。"}
            self.store.event(task_id, "audit_repair", "已安排审阅补正，正文未改变", target=target)
        stage = {"research": "topics", "report": "revision" if needs_manual or kind == "revision" else "writing",
                 "forward": "audit", "reverse": "audit", "global": "audit"}[packet["kind"]]
        self.store.update(task_id, stage=stage)
        review = packet["data"].get("review_plan")
        if review:
            # 签发的策略给出风险上限；领取时将实际额度同步给执行记录、审阅提示和工具中间件。
            quota = lookup_allowance(task, status, None, packet["data"], 0)
            if quota is not None:
                review["lookup_turns"] = min(review["lookup_turns"], quota)
        summary = {"summary": {**review, "candidate_count": len(packet["data"].get("comparison_evidence", []))}} if review else {}
        self.store.event(task_id, "packet_ready", "已领取科研工作包", packet_kind=packet["kind"],
                         target=packet["target"], revision=packet["revision"], packet_id=packet["packet_id"], **summary)
        route = ("repair" if (kind == "revision" or needs_manual) and not audit_fix else
                 "plan_research" if packet["kind"] == "research" else
                 "write_report" if packet["kind"] == "report" else "independent_review")
        return {"route": route, "packet": packet,
                "manual_request": manual if needs_manual else None, "repair_actions": [], "chapter_drafts": [],
                "research_progress": None, "audit_drafts": []}

    def schema(self, kind: str, *, partial: bool = False, research_stage: str | None = None,
               recheck: bool = False) -> dict:
        """复用公开 Schema，只保留模型负责生成的字段。"""
        name = RESULT_TYPES[kind]
        schema = copy.deepcopy(self.definitions[name])
        host_field = "executor" if kind in AUDIT_KINDS else "writer_context"
        schema["properties"].pop(host_field, None)
        schema["required"] = [field for field in schema["required"] if field != host_field]
        definitions = self.definitions.copy()
        reference = copy.deepcopy(definitions["reference"])
        reference["required"] = [key for key in reference["required"] if key not in {"quote", "start", "end"}]
        for coordinate in ("quote", "start", "end"):
            reference["properties"].pop(coordinate, None)
        reference["properties"]["passage_id"] = {"type": "string", "pattern": "^span:[0-9]+:[0-9]+$"}
        reference["required"].append("passage_id")
        reference["description"] = "照抄同一原文块的 evidence_id（含冒号后的定位，如 D2:p8，不能只写 D2）及其 passage_id。"
        definitions["reference"] = reference
        if research_stage == "outline":
            # 模型规划问题和拟用材料。后续章节只需提交一次发现，不再重复整份目录。
            plan = copy.deepcopy(definitions["plan"])
            plan["required"].append("chapters")
            definitions["plan"] = plan
            schema["properties"].pop("findings")
            schema["required"] = ["plan"]
        elif research_stage == "topic":
            finding = copy.deepcopy(definitions["finding"])
            finding["properties"].pop("id")
            finding["required"].remove("id")
            definitions["finding"] = finding
            schema["properties"].pop("plan")
            schema["required"] = ["findings"]
        elif kind == "research":
            # 问题关联的实际材料由证据归属计算，避免模型重复抄写一组易错标识。
            plan = copy.deepcopy(definitions.get("plan", {}))
            if plan:
                question = plan["properties"]["questions"]["items"]
                if "$ref" in question:
                    key = question["$ref"].split("/")[-1]
                    question = copy.deepcopy(definitions[key])
                    question["required"] = [name for name in question["required"] if name != "source_ids"]
                    definitions[key] = question
                else:
                    question["required"] = [name for name in question["required"] if name != "source_ids"]
                definitions["plan"] = plan
        if kind == "forward":
            if not recheck:
                schema["properties"].pop("confirmed_citations", None)
            claim = copy.deepcopy(definitions["claim"])
            claim["properties"].pop("binding_errors", None)
            # 登记仍使用完整契约。原句、空算式和空研究关联可由宿主无损补齐。
            claim["required"] = [key for key in claim["required"]
                                 if key not in {"start", "end", "quote", "statement", "numeric", "finding_ids",
                                                "limitations_in_text", "evidence"}]
            # 事实与反证必须交付原文。分析只用研究关联时可以省略空证据数组。
            claim["if"] = {"properties": {"kind": {"const": "fact"}}}
            claim["then"] = {"required": ["evidence"]}
            claim["properties"]["finding_ids"]["description"] = (
                "分析获得支持时列出真正支撑推断的研究编号。先核对本段所列编号与原文，依据不够时判 insufficient。")
            claim["properties"]["numeric"]["description"] = (
                "仅在要计算、换算或消歧时提供。日期、软件版本和设备型号逐字核实，不作为算式。")
            claim["properties"]["segment_id"] = {"type": "string", "pattern": "^body:[0-9]+:[0-9]+$"}
            claim["properties"]["limitation_segment_id"] = claim["properties"]["segment_id"]
            claim["anyOf"] = [{"required": ["segment_id"]}, {"required": ["quote"]}]
            definitions["claim"] = claim
            numeric = copy.deepcopy(definitions["numeric"])
            reported = numeric["properties"]["reported"]
            for coordinate in ("start", "end"):
                reported["properties"].pop(coordinate)
                reported["required"].remove(coordinate)
            reported["properties"]["literal"] = {"type": "string", "minLength": 1,
                                                   "description": "待审正文主张中逐字出现的完整数量和单位。"}
            reported["required"].append("literal")
            definitions["numeric"] = numeric
            # 同行汇总标签的单位坐标由程序从 Excel 原件编译，不要求审阅者推算字符位置。
            numeric["properties"]["inputs"]["items"]["properties"].pop("unit_cell", None)
            # 数字输入同样可用原样文本定位，保留坐标和单元格兼容已有检查点。
            numeric["properties"]["inputs"]["items"]["properties"]["literal"] = {"type": "string", "minLength": 1}
            numeric["properties"]["inputs"]["items"]["properties"]["passage_id"] = {
                "type": "string", "pattern": "^span:[0-9]+:[0-9]+$"}
        if kind == "report":
            paragraph = copy.deepcopy(definitions["paragraph"])
            paragraph["properties"].pop("text")
            paragraph["properties"].pop("citations")
            paragraph["required"] = ["paragraph_id", "role", "finding_ids", "segments"]
            paragraph["properties"]["segments"] = {
                "type": "array", "minItems": 1, "items": {
                    "type": "object", "additionalProperties": False, "required": ["text", "evidence_ids"],
                    "properties": {"text": {"type": "string", "minLength": 1,
                                            "description": "此处写报告中的中文正文片段。"},
                                   "evidence_ids": {**definitions["citation"]["properties"]["evidence_ids"],
                                                    "minItems": 0}},
                },
            }
            definitions["paragraph"] = paragraph
            if partial:
                segments = paragraph["properties"]["segments"]
                segments["items"] = {"anyOf": [segments["items"], {
                    "type": "object", "additionalProperties": False, "required": ["keep"],
                    "properties": {"keep": {"type": "integer", "minimum": 1,
                                            "description": "原段落内不变片段的序号，从1开始，原文和引用均保留。"}}}]}
                schema = {"type": "object", "additionalProperties": False, "required": ["updates"], "properties": {
                    "updates": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                        "required": ["chapter_id", "paragraph"], "properties": {
                            "chapter_id": {"type": "string"}, "paragraph": {"$ref": "#/$defs/paragraph"},
                        }}},
                }}
        # 仅发送当前结果真正引用的定义，避免每个小审阅反复携带整个数据契约。
        needed = set()

        def collect(value):
            """递归收集 Schema 引用，循环定义只展开一次。"""
            if isinstance(value, dict):
                ref = value.get("$ref", "")
                if ref.startswith("#/$defs/") and ref[8:] not in needed:
                    needed.add(ref[8:])
                    collect(definitions[ref[8:]])
                for item in value.values():
                    collect(item)
            elif isinstance(value, list):
                for item in value:
                    collect(item)

        collect(schema)
        return {"title": "YanxuWorkResult", "description": "登记当前科研工作包结果",
                **schema, "$defs": {key: definitions[key] for key in sorted(needed)}}

    def passages(self, text: str, offset: int) -> list[dict]:
        """为英文 PDF 和中文文档提供带原始字符区间的候选短段。"""
        # 解析器输出的普通表格行保持完整，避免把数值拆离表头、行标签及单元格坐标。
        if offset == 0 and text.startswith("表头：") and len(text) <= 1000:
            return [{"passage_id": f"span:0:{len(text)}", "text": text}]
        spans = []
        for match in re.finditer(r"[^。！？!?]+(?:[。！？!?]|\.(?=\s|$))?|[。！？!?]", text):
            # PDF 面板中的长段按固定区间拆开，保留断行和真实字符坐标。
            for start in range(match.start(), match.end(), 260):
                end = min(start + 260, match.end())
                if text[start:end].strip():
                    spans.append({"passage_id": f"span:{offset + start}:{offset + end}", "text": text[start:end]})
        return spans

    def evidence_excerpt(self, entry: dict, limit: int | None = None) -> dict:
        """模型只接收一次带坐标的原文，保留总长度和下一次补读的起点。"""
        text = entry["text"][:limit]
        projected = {key: value for key, value in entry.items() if key != "text"}
        projected["passages"] = self.passages(text, 0)
        projected["next_offset"] = len(text) if len(text) < entry["total_chars"] else None
        # 短段内的后文可能才给出数字、分母或条件。保留分句入口，让审阅者明确选择是否连读整段。
        if projected["next_offset"] is None and len(projected["passages"]) > 1 and len(text) <= 500:
            projected["whole_passage_id"] = f"span:0:{len(text)}"
        return projected

    @staticmethod
    def body_segments(paragraph: dict) -> tuple[list, list]:
        """事实和适用条件均允许指向实际分句。生成与登记共用同一份分段规则。"""
        text = paragraph["text"]
        boundaries = {0, len(text)}
        boundaries.update(match.end() for match in re.finditer(r"[。！？；;]+[”’」』）]*", text))
        citations = []
        for index, cite in enumerate(paragraph["citations"], 1):
            left, right = cite["start"], cite["start"] + len(cite["text"])
            boundaries.update((left, right))
            citations.append({"id": index, "start": left, "end": right, "evidence_ids": cite["evidence_ids"]})
        ordered = sorted(boundaries)
        segments = []
        for left, right in zip(ordered, ordered[1:]):
            refs = [cite["id"] for cite in citations if cite["start"] <= left and right <= cite["end"]]
            segments.append({"segment_id": f"body:{left}:{right}", "text": text[left:right], "citations": refs})
        return segments, citations

    def forward_context(self, data: dict) -> dict:
        """在同一次独立审阅中按引文和分句定位正文。原工作包保留完整文字，供宿主校验。"""
        paragraph = data["paragraph"]
        segments, citations = self.body_segments(paragraph)
        meta = {key: value for key, value in paragraph.items() if key not in {"text", "citations"}}
        # 证据区间已在 passage_id 中给出，不让模型再抄写字符坐标。普通工具仍保留分页元数据。
        compact = {k: v for k, v in data.items() if k not in {"writer_context_id", "requirements", "task"}}
        compact["evidence"] = [self.evidence_excerpt(entry) for entry in data.get("evidence", [])]
        if data.get("comparison_evidence"):
            compact["comparison_evidence"] = [{k: item[k] for k in (
                "evidence_id", "source_name", "location", "section_path", "passage_id", "text") if k in item}
                                              for item in data["comparison_evidence"]]
        return {"data": {**compact, "paragraph": {**meta, "citations": citations}},
                "body_segments": segments}

    def packet_tools(self, task_id: str, packet: dict, meter: RunMeter) -> list:
        """对 Agent 暴露只读原始资料工具；工作包 ID 由宿主固定。"""
        packet_id = packet["packet_id"]
        ids = MaterialIds(packet["data"].get("sources", []))

        async def read(operation: str, **values):
            """材料错误转为工具错误，避免错误文本进入系统日志。"""
            meter.guard()
            try:
                return await asyncio.to_thread(getattr(self.bridge, operation), task_id, packet_id=packet_id, **values)
            except (ValueError, KeyError):
                raise ToolException("当前工作包无法读取此项，请核对证据 ID、来源 ID 或分页参数。") from None

        def evidence_key(evidence_id, evidence):
            """沿用旧检查点中的 evidence 入参，新调用统一使用证据对象的 evidence_id。"""
            evidence_id, evidence = ids.resolve(evidence_id), ids.resolve(evidence)
            if not (evidence_id or evidence) or evidence_id and evidence and evidence_id != evidence:
                raise ToolException("请提供唯一的 evidence_id。目录 node_id 须先交给 navigate_materials 展开。")
            return evidence_id or evidence

        @tool
        async def read_evidence(evidence_id: str | None = None, offset: int = 0, limit: int = 4000,
                                evidence: str | None = None) -> dict:
            """用 evidence_id 读取原文。目录请用 navigate_materials(node_id) 展开，长块按 next_offset 补读。"""
            evidence = evidence_key(evidence_id, evidence)
            if packet["kind"] == "forward" and offset == 0 and any(
                    e["evidence_id"] == evidence and len(e["text"]) == e["total_chars"]
                    for e in packet["data"].get("evidence", [])):
                meter.guard()
                return ids.apply({"evidence_id": evidence, "complete": True,
                                  "message": "该块已完整附在 data.evidence，请直接使用对应 passages。"})
            result = await read("read", evidence=evidence, offset=max(0, offset), limit=min(4000, max(100, limit)))
            passages = self.passages(result["text"], result["offset"])
            return ids.apply({"evidence_id": evidence, **source_position(result), "total_chars": result["total_chars"],
                              "next_offset": result["next_offset"], "passages": passages})

        @tool
        async def search_materials(query: str, source_id: str | None = None) -> dict:
            """在本任务登记的参考材料内检索证据，可指定来源缩小范围。"""
            result = await read("search", query=query[:300], source_id=ids.resolve(source_id), limit=5)
            items = []
            for item in result["items"]:
                body = item["text"]
                words = sorted(re.findall(r"[A-Za-z0-9.-]+|[\u3400-\u9fff]{2,}", query), key=len, reverse=True)
                hit = next((body.lower().find(word.lower()) for word in words if word.lower() in body.lower()), 0)
                start, end = max(0, hit - 180), min(len(body), hit + 330)
                items.append({"evidence_id": item["block_id"], **source_position(item), "source": item["source_name"],
                              "passage_id": f"span:{start}:{end}",
                              "start": start, "end": end, "text": body[start:end], "total_chars": len(body)})
            return ids.apply({"items": items})

        @tool
        async def evidence_context(evidence_id: str | None = None, evidence: str | None = None) -> dict:
            """用 evidence_id 读取相邻原文和表头，核对对象、口径与单位。"""
            result = await read("context", evidence=evidence_key(evidence_id, evidence), neighbors=1)
            result["blocks"] = [self.evidence_excerpt(block, 950) for block in result["blocks"][:5]]
            return ids.apply(result)

        @tool
        async def navigate_materials(source_id: str | None = None, offset: int = 0,
                                     node_id: str | None = None) -> dict:
            """source_id 列目录，node_id 展开章节或工作表。仅 evidence_id 可用于取证，offset 翻页。"""
            meter.guard()
            try:
                result = await asyncio.to_thread(self.bridge.navigate, task_id, source_id=ids.resolve(source_id),
                                                 node_id=ids.resolve(node_id), offset=max(0, offset), limit=20)
                return ids.apply(result)
            except (ValueError, KeyError):
                raise ToolException("请用 source_id 指定文件，或用 node_id 展开该文件中的目录节点。") from None

        @tool
        async def locate_text(text: str, evidence: str | None = None, offset: int = 0) -> dict:
            """查找逐字片段的字符范围。正审可省略 evidence 查当前正文；量值片段应含数值和单位。"""
            if not text or len(text) > 800:
                raise ToolException("请输入长度不超过 800 字符的逐字片段。")
            if evidence:
                found = await read("read", evidence=ids.resolve(evidence), offset=max(0, offset), limit=12000)
                body, base, next_offset = found["text"], found["offset"], found["next_offset"]
            else:
                body = (packet["data"].get("paragraph") or {}).get("text", "")
                base, next_offset = 0, None
            matches = [{"start": base + match.start(), "end": base + match.end()}
                       for match in re.finditer(re.escape(text), body)][:12]
            return {"matches": matches, "next_offset": next_offset}

        @tool
        async def check_quantity(spec: dict, paragraph_text: str = "") -> dict:
            """预先复算 numeric 声明。正文和原文量值可给 literal，结果同时检查单位及统计口径。"""
            from ..research.verification import check_numeric

            meter.guard()
            corpus = await asyncio.to_thread(self.bridge.corpus, task_id)
            blocks = {block["block_id"]: block for source in corpus["sources"]
                      if source["role"] == "reference" for block in source["blocks"]}
            body = (packet["data"].get("paragraph") or {}).get("text") or paragraph_text
            value = ids.apply(copy.deepcopy(spec), restore=True)
            try:
                self.bind_quantity(value, body, {key: block["text"] for key, block in blocks.items()}, block_records=blocks)
            except (ValueError, KeyError) as error:
                raise ToolException(str(error)) from None
            return ids.apply(check_numeric(value, blocks, body))

        for item in (read_evidence, search_materials, evidence_context):
            item.handle_tool_error = True
        for item in (locate_text, navigate_materials, check_quantity):
            item.handle_tool_error = True
        return [read_evidence, search_materials, evidence_context, navigate_materials, locate_text, check_quantity]

    def build_agent(self, model, tools: list, kind: str, *, partial: bool = False, review: dict | None = None,
                    chapter_revision: bool = False, research_stage: str | None = None, lookup_limit: int | None = None,
                    recheck: bool = False):
        """主 Agent 按需委派专家；审阅 Agent 仅获得只读取证工具。"""
        restricted = [FilesystemPermission(operations=["write", "read"], paths=["/**"], mode="deny")]
        if kind in AUDIT_KINDS or chapter_revision or research_stage:
            specialists = None
        else:
            specialist = "research-expert" if kind == "research" else "writing-expert"
            specialists = [{"name": specialist, "description": "独立补查多源证据或改进复杂章节，返回发现与证据 ID",
                            "system_prompt": expert_prompt(),
                            "tools": tools, "permissions": restricted, "middleware": [WorkPacketBound(4, structured=False)]}]
        turns, allowed = EVIDENCE_TURNS[kind], None
        if chapter_revision:
            # 逐章修订已有具体原句和审阅依据，只需一轮并行补查，免去重复规划与全稿委派。
            turns = 2
            allowed = frozenset({"read_evidence", "search_materials", "evidence_context", "check_quantity", "navigate_materials"})
        if research_stage == "outline":
            allowed = frozenset({"write_todos", "read_evidence", "navigate_materials"})
        if research_stage == "topic":
            allowed = frozenset({"read_evidence", "search_materials", "evidence_context", "navigate_materials"})
        if kind == "forward" and review:
            # 原文齐备时省去重复打开同一块的轮次，缺页、缺证或否定性判断保留补查通道。
            turns = min(turns, review["lookup_turns"])
            allowed = {"search_materials", "evidence_context"}
            if review["mode"] == "investigate":
                allowed.update({"read_evidence", "navigate_materials"})
            if "quantity" in review["signals"] or "comparison" in review["signals"]:
                allowed.add("check_quantity")
            allowed = frozenset(allowed)
        # 独立审阅只处理一个工作包，不附加主 Agent 的待办工具、指引及历史。
        if lookup_limit is not None:
            turns = min(turns, lookup_limit)
        middleware = []
        if kind == "research" and research_stage != "topic":
            # 任务已在主研究阶段规划，逐章写作和独立审阅不再反复附带整套通用待办指引。
            middleware.append(TodoListMiddleware(
                system_prompt="按研究问题组织待办，避免重复登记同一计划。",
                tool_description="一次提交完整研究待办，逐项写明具体工作和真实状态。每轮至多调用一次。"))
        middleware.append(WorkPacketBound(turns, allowed=allowed, expert=specialists[0]["name"] if specialists else None))
        return create_deep_agent(model, tools=tools, system_prompt=agent_prompt(research_stage or kind), subagents=specialists,
                                 permissions=restricted,
                                 middleware=middleware,
                                 checkpointer=self.saver, response_format=ToolStrategy(
                                     self.schema(kind, partial=partial, research_stage=research_stage, recheck=recheck)),
                                 name="audit-agent" if kind in AUDIT_KINDS else "research-orchestrator")

    async def revision_feedback(self, task_id: str, issues: list[dict]) -> list[dict]:
        """向修订作者显示失败主张及审阅理由，避免只凭错误代号猜测。"""
        wanted = {issue["claim_id"] for issue in issues if issue.get("claim_id")}
        if not wanted:
            return []
        artifact = await asyncio.to_thread(self.bridge.artifact, task_id, kind="claims")
        return [{field: claim[field] for field in ("claim_id", "statement", "quote", "reason", "verdict", "evidence", "numeric_results", "finding_ids") if field in claim}
                for claim in artifact["data"] if claim.get("claim_id") in wanted]

    async def run_agent(self, state: ResearchState, packet: dict, task: dict, correction: str = "", round_no: int = 0,
                        previous_result: dict | None = None) -> dict:
        """用单独的图线程保存工作包推理状态，隔绝作者与审阅输入。"""
        task_id, kind = state["task_id"], packet["kind"]
        settings = task["run_settings"]
        role = "audit-agent" if kind in AUDIT_KINDS else "research-orchestrator"
        scope = self.timing[task_id]
        ids = MaterialIds(packet["data"].get("sources", []))
        meter = RunMeter(self.store, task_id, settings, name=role, started=scope[0], elapsed=scope[1], ids=ids)
        model = self.model_factory(self.store.api_key(), settings)
        partial = kind == "report" and bool(packet["data"].get("current_report"))
        review = packet["data"].get("review_plan")
        revision_scope = packet["data"].get("revision_scope")
        research_stage = packet["data"].get("research_stage")
        recheck = bool(packet["data"].get("recheck_citations"))
        agent = self.build_agent(model, self.packet_tools(task_id, packet, meter), kind, partial=partial,
                                 review=review, chapter_revision=bool(revision_scope), research_stage=research_stage,
                                 lookup_limit=packet.get("lookup_limit"), recheck=recheck)
        context_id = f"{task['thread_id']}-{packet['packet_id']}"
        # 写作使用片段契约，恢复旧工作包时先完成当前版本的结构化写作。
        suffix = {"report": "-segments", "forward": "-numeric"}.get(kind, "")
        if kind in {"research", "forward"}:
            suffix += "-source-spans"
        if research_stage:
            suffix += "-" + research_stage + "-" + packet["data"].get("topic", {}).get("chapter_id", "plan")
        if review:
            suffix += "-" + review["mode"]
        if revision_scope:
            suffix += "-revision-" + revision_scope["chapter_id"]
        if packet["data"].get("writing_scope"):
            suffix += "-" + packet["data"]["writing_scope"]["chapter_id"]
        if packet["data"].get("review_scope"):
            suffix += ("-group-" + str(packet["data"]["review_scope"].get("group_size", 2))
                       + "-part-" + str(packet["data"]["review_scope"]["index"]))
        generation = task.get("packet_generation")
        execution_thread = f"{context_id}-{round_no}{suffix}" + (f"-{generation}" if generation else "")
        if correction:
            # 相同反馈复用检查点，反馈改变时不重复领取旧的错误答案。
            execution_thread += "-" + hashlib.sha256(correction.encode("utf-8")).hexdigest()[:10]
        config = {"configurable": {"thread_id": execution_thread}, "recursion_limit": 96, "callbacks": [meter]}
        data = {"kind": kind, "target": packet["target"], "data": packet["data"]}
        if packet.get("lookup_limit") is not None and not review:
            data["lookup_turns"] = packet["lookup_limit"]
        if state.get("manual_request"):
            data["revision_request"] = task.get("revision_request")
        if kind == "report":
            minimum = packet["data"]["task"]["min_length"]
            data["writing_contract"] = (f"正文至少 {minimum} 个汉字。只数汉字，英文、数字和标点不计入。"
                                        "逐一修正可执行的评审问题。分析或范围限定可写成独立片段。"
                                        "逐句标注来源，每个需引用的片段只陈述一项事实，且应能独立读通。"
                                        "纯分析片段不标引用，其所在段落的 finding_ids 应关联推断依据。")
            issues = packet["data"].get("issues", [])
            actions = state.get("repair_actions", [])
            data["revision_feedback"] = await self.revision_feedback(task_id, issues)
            # 兼容旧检查点里携带完整主张的动作。保留每条问题，不再重复发送原文和审阅理由。
            if actions and len(actions) == len(issues) and all(
                action.get("claim_id") == issue.get("claim_id") and action.get("code") == issue["code"]
                and action.get("target") == issue.get("target") for action, issue in zip(actions, issues)
            ):
                data["data"] = {key: value for key, value in packet["data"].items() if key != "issues"}
                data["repair_actions"] = [{**issue, "action": action["action"]} for action, issue in zip(actions, issues)]
            else:
                data["repair_actions"] = actions
            if partial:
                data["writing_contract"] += ("本次仅提交 updates 数组，每项指定 chapter_id 及完整 paragraph。"
                                             "已有 paragraph_id 替换该段，新 ID 在指定章节末尾追加。未提交的段落保持原样。")
            if revision_scope:
                data["revision_feedback"] = compact_feedback(data["revision_feedback"])
                data["writing_contract"] = (
                    f"只修订 {revision_scope['chapter_id']}，本章保留至少 {revision_scope['min_chars']} 个正文汉字。"
                    "依据本章具体审阅问题和原文定点改写。只提交 updates，写明 chapter_id 和完整 paragraph。"
                    "保留原 paragraph_id，不改的段落不提交。逐项核对必引文件，修正归属，收窄无依据的结论。"
                    "保留关键证据与分析，优先替换、删繁和合并重复论证，避免篇幅逐轮增长。"
                    "直接写给报告读者，删除检索经过、工作包或审核说明。修复意见只用于改稿，不抄入正文。"
                    "需要补查时在一轮内并行读完，已有充分证据可直接提交。")
                if brief := paragraph_brief(packet["data"], self.chapter_chars):
                    data["rewrite"] = brief
                    data["writing_contract"] += (
                        f"未涉及的正文已有 {brief['retained_chars']} 汉字。逐一重写 rewrite.paragraph_ids，"
                        f"每段以 {brief['suggested_chars_each']} 汉字为目标。每段回答一个问题，"
                        "选最能说明判断的事实与必要的反例，用原件的条件和口径重新写，舍弃枝节数字，"
                        "不在长段后追加解释。每条事实单独一个片段，表格举例逐项引用对应行。"
                        "uncited_fact 须给原句补上确切来源或删除该事实。分析另写片段，说明判断的依据与边界。")
            if target := (packet["data"].get("user_scope") or {}).get("paragraph_id"):
                data["writing_contract"] = (
                    f"只允许修改段落 {target}。提交一个 updates 元素，原样保留段落编号和章节编号。"
                    f"该段修订后至少保留 {revision_scope['min_chars']} 个正文汉字。"
                    "针对用户的具体意见改写，核对建议涉及的原件。其他段落不得新增、删除、替换。")
            if partial:
                data["writing_contract"] += ('只返回实际改变的段落。段内未改片段在 segments 中用 {"keep":原序号} '
                                             '保留，序号从1开始，引用随原文保留。修改的片段写 text 与 evidence_ids。')
            if packet["data"].get("writing_scope"):
                scope = packet["data"]["writing_scope"]
                data["writing_contract"] = (f"此次只写 {scope['title']}，chapter_id={scope['chapter_id']}。"
                                            f"本章正文至少 {scope['min_chars']} 汉字，建议 {scope['min_chars'] + 150} 至 "
                                            f"{scope['min_chars'] + 450} 个汉字。分成自然段，每段约 200 至 300 汉字。只计算汉字。"
                                            "只提交这一章，段落 ID 加章节前缀。先核对本章要求的材料种类，逐段关联实际使用的研究认识。"
                                            "事实片段附对应证据，纯分析片段的 evidence_ids 留空，避免重复概述。")
        elif kind == "forward":
            data.update(self.forward_context(packet["data"]))
            data["review_contract"] = ("body_segments 顺序组成正文，citations 对应 paragraph.citations 的 id。"
                                       "事实须位于本引文内。对每条成立的分析，须从 finding_candidates 选择"
                                       "能支持该分析的 finding_ids，不能只填 evidence。")
            if recheck:
                data["review_contract"] += ("对 recheck_citations 按当前语境和原件重新核对。仅当整条引文的所有事实、"
                                            "限定和归属均获支持时，可在 confirmed_citations 返回该序号，省去重复填表。"
                                            "有疑问或变化的请逐项填写 claims，二者不能重叠。")
        if correction:
            data["validation_feedback"] = correction
            if previous_result is not None:
                # 校验补正只修上次提交的问题字段，减少重新检索和重写带来的漂移。
                data["previous_result"] = previous_result
        data["data"] = model_data(data["data"])
        content = json.dumps(ids.apply(data), ensure_ascii=False, separators=(",", ":"))
        first_input = {"messages": [{"role": "user", "content": content}]}

        async def isolated_attempt():
            """在独立的公开调用上下文查询或续接工作包图。"""
            with tracing_context(enabled=False):
                checkpoint = await agent.aget_state(config)
                if checkpoint.values.get("structured_response"):
                    return checkpoint.values
                if checkpoint.values.get("messages") and not checkpoint.next:
                    # 本轮已经结束但没有合法结果，恢复时重放同一失败，进入已保存的补正轮次。
                    # 用户主动重试会分配新的 packet_generation，仍能发起一次全新的模型尝试。
                    return checkpoint.values
                try:
                    return await agent.ainvoke(None if checkpoint.next else first_input, config, durability="sync")
                except (GraphRecursionError, MissingResult):
                    # 结构化结果可能已由 ToolStrategy 校验并持久登记，最后的框架节点尚未退出。
                    final = await agent.aget_state(config)
                    if final.values.get("structured_response"):
                        return final.values
                    raise

        for attempt in range(3):
            try:
                result = await asyncio.create_task(isolated_attempt(), context=contextvars.Context())
                break
            except Exception as error:
                if not temporary_error(error):
                    raise
                if meter.unconfirmed_call:
                    # 只有确认未发出请求的临时故障可以自动重试，未知费用由本人决定是否继续。
                    raise QuotaStop("unsettled", "模型连接中断，缺少用量回执。已保留预留额度，请核对后手动继续。") from error
                if attempt == 2:
                    raise
                self.store.event(task_id, "retry", "暂时故障，准备重试", agent=role,
                                 attempt=attempt + 1, error_type=type(error).__name__)
                await asyncio.sleep((2 ** attempt) + random.uniform(0, 0.25))
                meter.guard()
        response, recovered = checked_result(result, self.schema(kind, partial=partial, research_stage=research_stage,
                                                                 recheck=recheck))
        response = ids.apply(response, restore=True)
        if recovered:
            self.store.event(task_id, "format_recovered", "已无损修复提交格式并重新校验", packet_kind=kind)
        if kind == "report":
            response["writer_context"] = context_id
        if kind in AUDIT_KINDS:
            response["executor"] = {"mode": "isolated", "context_id": context_id,
                                    "writer_context_id": packet["data"].get("writer_context_id") or "unknown-writer",
                                    "engine": settings["model"]}
        return response

    async def bind_anchors(self, task_id: str, packet: dict, answer: dict) -> None:
        """回填模型明确选择的原文区间，并定位逐字正文引文。"""
        kind = packet["kind"]
        items = answer.get("findings", []) if kind == "research" else answer.get("claims", [])
        refs = [ref for item in items for ref in item.get("evidence", [])]
        if refs or kind in {"forward", "report"}:
            corpus = await asyncio.to_thread(self.bridge.corpus, task_id)
            blocks = {block["block_id"]: block["text"] for source in corpus["sources"]
                      if source["role"] == "reference" for block in source["blocks"]}
            block_records = {block["block_id"]: block for source in corpus["sources"]
                             if source["role"] == "reference" for block in source["blocks"]}
            if kind == "research":
                # 有时模型把任务要求单列为一条“发现”。只排除完全来自要求文件的记录，
                # 不删混合来源中的单条反证，不把委托要求转换成任何事实。原件仍随写作包提供。
                requirements = {b["block_id"] for src in corpus["sources"] if src["role"] == "requirements"
                                for b in src["blocks"]}
                notes = [item for item in items if item.get("evidence") and all(
                    ref["evidence_id"] in requirements for ref in item["evidence"])]
                if notes:
                    retained = [item for item in items if item not in notes]
                    if not retained:
                        raise AnchorError("全部研究认识仅引用了任务要求，请从参考材料中查找事实依据。")
                    answer["findings"] = retained
                    refs = [ref for item in retained for ref in item.get("evidence", [])]
                    self.store.event(task_id, "requirements_separated", "已将任务要求与研究发现分开",
                                     summary={"excluded": len(notes), "retained": len(retained)})
                if any(ref["evidence_id"] in requirements for ref in refs):
                    raise AnchorError("研究认识中混入任务要求，请核对每条依据，事实只能使用参考原件。")
            source_ids = {source["source_id"] for source in corpus["sources"] if source["role"] == "reference"}
            viewed = None
            resolved_aliases = {}
            for ref in refs:
                if ref["evidence_id"] in source_ids and ref["evidence_id"] not in blocks:
                    if viewed is None:
                        viewed = await asyncio.to_thread(self.bridge.evidence_scope, task_id, packet["packet_id"])
                    candidates = [eid for eid in viewed if eid.startswith(ref["evidence_id"] + ":") and eid in blocks]
                    if len(candidates) == 1:
                        # 模型误填文件编号时，仅用本包唯一已呈现的原文块纠正，多个候选必须重新选择。
                        resolved_aliases[ref["evidence_id"]] = candidates[0]
                        ref["evidence_id"] = candidates[0]
                    else:
                        # 反馈沿用本工作包的短编号，避免把内部 UUID 误当作新材料交给模型。
                        ids = MaterialIds(packet.get("data", {}).get("sources", []))
                        short = ids.apply(ref["evidence_id"], field="source_id")
                        options = ids.apply(candidates[:12], field="evidence_ids")
                        raise AnchorError(f"{short} 是材料编号，请给每条依据填完整 evidence_id，例如本包已呈现的 {options}。")
                body = blocks.get(ref["evidence_id"], "")
                selected_passage = bool(ref.get("passage_id"))
                if selected_passage:
                    _, start, end = ref.pop("passage_id").split(":")
                    start, end = int(start), int(end)
                elif ref.get("quote"):
                    start, end = self.locate_source(body, ref["quote"], ref.get("start", -1))
                else:
                    start, end = ref["start"], ref["end"]
                if not 0 <= start < end <= len(body) or not body[start:end].strip():
                    if ref.get("quote"):
                        start, end = self.locate_source(body, ref["quote"])
                    else:
                        choices = self.passages(body[:700], 0)
                        raise AnchorError(f"证据 {ref['evidence_id']} 共 {len(body)} 字符，"
                                          f"范围 {start}:{end} 无效。可用原文候选为 {json.dumps(choices, ensure_ascii=False)}")
                old = ref.get("quote")
                if old and not selected_passage and old != body[start:end]:
                    # PDF 断行可确定性地映射回原范围，登记的仍是原件中的逐字文本。
                    start, end = self.locate_source(body, old, start)
                ref.update(start=start, end=end, quote=body[start:end])
            if kind == "research" and "plan" in answer:
                try:
                    validate_plan(answer["plan"], packet.get("data", {}).get("task", {}).get("chapters", []))
                except ValueError as error:
                    raise AnchorError(str(error)) from error
                owners = {block["block_id"]: source["source_id"] for source in corpus["sources"]
                          if source["role"] == "reference" for block in source["blocks"]}
                actual = {}
                for finding in answer["findings"]:
                    actual.setdefault(finding["question_id"], set()).update(
                        owners[ref["evidence_id"]] for ref in finding["evidence"] if ref["evidence_id"] in owners)
                valid = set(owners.values())
                for question in answer["plan"]["questions"]:
                    if question["id"] not in actual:
                        raise AnchorError(f"问题 {question['id']} 尚无研究发现，请补查并保留其余已核实内容。")
                    question["source_ids"] = sorted((set(question.get("source_ids", [])) & valid)
                                                    | actual.get(question["id"], set()))
        if kind == "report":
            labels = CitationLabels(corpus, resolve_id=MaterialIds(packet["data"].get("sources", [])).resolve)
            if "updates" in answer:
                # 每段完整替换，其他内容逐字保留，依赖图据此只失效受影响的审阅。
                report = copy.deepcopy(packet["data"]["current_report"])
                chapters = {chapter["chapter_id"]: chapter for chapter in report["chapters"]}
                seen = set()
                for update in answer.pop("updates"):
                    chapter = chapters.get(update["chapter_id"])
                    paragraph = update["paragraph"]
                    pid = paragraph["paragraph_id"]
                    if chapter is None or pid in seen:
                        raise AnchorError("段落修改须指向当前章节且每个段落只提交一次")
                    seen.add(pid)
                    found = [(item, at) for item in report["chapters"] for at, value in enumerate(item["paragraphs"])
                             if value["paragraph_id"] == pid]
                    if found and found[0][0]["chapter_id"] != update["chapter_id"]:
                        raise AnchorError("段落 ID 不能从另一个章节迁移，请使用所属章节")
                    if any("keep" in part for part in paragraph["segments"]):
                        source = editable_paragraph(chapter["paragraphs"][found[0][1]]) if found else {}
                        prior = source.get("segments", [])
                        indices = [part["keep"] for part in paragraph["segments"] if "keep" in part]
                        if len(indices) != len(set(indices)) or any(not 1 <= i <= len(prior) for i in indices):
                            raise AnchorError(f"段落 {pid} 的 keep 只能引用一次该段已有的 1 至 {len(prior)} 号片段。")
                        paragraph["segments"] = [prior[part["keep"] - 1] if "keep" in part else part
                                                 for part in paragraph["segments"]]
                    if found:
                        chapter["paragraphs"][found[0][1]] = paragraph
                    else:
                        chapter["paragraphs"].append(paragraph)
                answer["report"] = report
            for chapter in answer["report"]["chapters"]:
                for paragraph in chapter["paragraphs"]:
                    if "segments" not in paragraph:
                        # 兼容旧作者写入正文的模型短编号。仅在自动修订的目标章节内重建正式引文。
                        if packet["data"].get("revision_scope") and not packet["data"].get("user_scope"):
                            labels.clean_draft(paragraph)
                        continue
                    research = packet["data"].get("research")
                    if research and set(paragraph["finding_ids"]) - {f["id"] for f in research["findings"]}:
                        raise AnchorError(f"段落 {paragraph['paragraph_id']} 含本章未提供的研究编号。"
                                          "请只关联真正支撑当前分析的研究发现，缺少依据时收窄表述。")
                    parts, citations, start = [], [], 0
                    for segment in paragraph.pop("segments"):
                        text = segment["text"]
                        if segment["evidence_ids"]:
                            citations.append({"text": text, "start": start, "evidence_ids": segment["evidence_ids"]})
                        parts.append(text)
                        start += len(text)
                    paragraph.update(text="".join(parts), citations=citations)
                    labels.clean_draft(paragraph)
                    invalid = {eid for cite in citations for eid in cite["evidence_ids"]
                               if not blocks.get(eid, "").strip()}
                    if invalid:
                        requirements = {block["block_id"] for source in corpus["sources"] if source["role"] == "requirements"
                                        for block in source["blocks"]}
                        if invalid & requirements:
                            raise AnchorError(f"段落 {paragraph['paragraph_id']} 的 {sorted(invalid & requirements)} 属于任务要求，不能充当事实证据。"
                                              "若该片段仅解释本章任务或范围，保留文字并将该 segment 的 evidence_ids 设为 []。"
                                              "若陈述外部事实，则换成 reference 材料中的实际依据。")
                        raise AnchorError(f"段落 {paragraph['paragraph_id']} 引用了不存在或没有正文的证据 {sorted(invalid)}。"
                                          "请读取该材料导航，选择真实原文块，或删除没有依据的事实。")
        if kind == "forward":
            from ..research.numeric_recovery import verified_direct_interval

            body = packet["data"]["paragraph"]["text"]
            selections = None
            for claim in answer["claims"]:
                # 没有明确确认的限定一律待修，不让一个空布尔字段阻断其他判断或自动获得通过。
                claim.setdefault("limitations_in_text", False)
                claim.setdefault("evidence", [])
                if selected := claim.pop("limitation_segment_id", None):
                    if selections is None:
                        parts, _ = self.body_segments(packet["data"]["paragraph"])
                        selections = {p["segment_id"]: p["text"] for p in parts if p["text"].strip()}
                    # 由模型明确判断条件已写出。程序只照录选区，不能把审阅建议补成正文。
                    if (not claim["limitations_in_text"] or selected not in selections
                            or claim.get("limitation_text", "") not in selections[selected]):
                        raise AnchorError("限定条件与所选正文片段不符，请核对原句；未写明时填 false 并移除选区。")
                    claim.setdefault("limitation_text", selections[selected])
                if claim.get("segment_id"):
                    _, left, right = claim.pop("segment_id").split(":")
                    start, end = int(left), int(right)
                    if not 0 <= start < end <= len(body):
                        raise AnchorError("正文片段 ID 超出本次审阅范围，请选择 body_segments 中的片段")
                    # 同时给出分句与逐字短引时，优先取唯一命中的子句，避免把邻近事实的数字算到本主张。
                    quote = claim.get("quote")
                    if quote and body[start:end].count(quote) == 1:
                        start += body[start:end].index(quote)
                        end = start + len(quote)
                    claim.update(start=start, end=end, quote=body[start:end])
                else:
                    start = self.locate_exact(body, claim["quote"], claim.get("start", -1))
                    claim.update(start=start, end=start + len(claim["quote"]))
                claim.setdefault("statement", claim["quote"])
                claim.setdefault("numeric", [])
                claim.setdefault("finding_ids", [])
                offered = packet["data"].get("finding_candidates")
                if offered is not None and set(claim["finding_ids"]) - {f["finding_id"] for f in offered}:
                    raise AnchorError("请只从本次审阅给出的 finding_candidates 选择有关联的研究依据。")
                if claim["kind"] == "analysis" and not claim["finding_ids"]:
                    # 不把整段的多个发现批量赋给每条分析。只有唯一、仍属于本章候选的关联方可沿用。
                    linked = packet["data"]["paragraph"].get("finding_ids", [])
                    if len(linked) == 1 and (offered is None or any(f["finding_id"] == linked[0] for f in offered)):
                        claim["finding_ids"] = list(linked)
                compiled, errors = [], []
                for number in claim["numeric"]:
                    for item in number["inputs"]:
                        item["evidence_id"] = resolved_aliases.get(item["evidence_id"], item["evidence_id"])
                    if verified_direct_interval(claim, number):
                        # 登记时科研模块会再次核对区间两端并留下原文坐标，避免重复登记标量。
                        continue
                    try:
                        self.bind_quantity(number, body, blocks, claim_start=start, claim_quote=claim["quote"],
                                           references=claim["evidence"], block_records=block_records)
                        compiled.append(number)
                    except AnchorError as error:
                        # 无法复核的量值应成为明确待修问题，其他审阅结果仍然有效。
                        errors.append({"status": "undetermined", "code": "numeric_binding_invalid",
                                       "message": str(error), "semantic_support": "not_evaluated"})
                claim["numeric"] = compiled
                if errors:
                    claim["binding_errors"] = errors
                self.complete_direct_quantities(claim, body, blocks, block_records)
            if answer.get("confirmed_citations"):
                # 完整的新事实判断优先于同范围的复用请求，保留反证和所有待修项。局部重叠仍须补正。
                citations = packet["data"]["paragraph"]["citations"]
                reviewed = {(c["start"], c["end"]) for c in answer["claims"] if c["kind"] == "fact"}
                repeated = {i for i, cite in enumerate(citations, 1)
                            if i in packet["data"].get("recheck_citations", [])
                            and (cite["start"], cite["start"] + len(cite["text"])) in reviewed}
                remaining = [i for i in answer.pop("confirmed_citations") if i not in repeated]
                if remaining:
                    answer["confirmed_citations"] = remaining

    def complete_direct_quantities(self, claim: dict, body: str, blocks: dict, block_records: dict | None = None) -> None:
        """对已选支持原文中的唯一同值量值自动复核，不补写模型的语义判断。"""
        from ..research.numeric_recovery import direct_quantities

        records = block_records or {key: {"text": text, "role": "reference"} for key, text in blocks.items()}
        claim["numeric"].extend(direct_quantities(claim, body, records))

    def bind_quantity(self, number: dict, body: str, blocks: dict, *, claim_start: int = 0,
                      claim_quote: str | None = None, references: list[dict] | None = None,
                      block_records: dict | None = None) -> None:
        """将模型选择的原样量值映射至字符区间，数值与单位由科研模块另行复算。"""
        from ..research.numeric_recovery import unique_quantity_start
        from ..research.verification import compile_cell_quantity, compile_pdf_year_quantity, locate_quantity

        reported = number["reported"]
        left, right = claim_start, claim_start + len(claim_quote) if claim_quote is not None else len(body)
        if reported.get("literal"):
            literal = reported.pop("literal")
            region = claim_quote if claim_quote is not None else body
            offset = unique_quantity_start(region, literal)
            at = claim_start + (offset if offset is not None else self.locate_exact(region, literal, -1))
            left, right = at, at + len(literal)
        try:
            at, end = locate_quantity(body, reported, left, right)
        except ValueError as error:
            raise AnchorError("正文量值与当前主张不对应：" + str(error)) from None
        reported.update(start=at, end=end)
        for item in number["inputs"]:
            selected, region = item.pop("literal", None), item.pop("passage_id", None)
            if "cell" in item:
                try:
                    item.update(compile_cell_quantity((block_records or {}).get(item["evidence_id"], {}), item))
                except ValueError as error:
                    raise AnchorError("表格量值无法核对：" + str(error)) from None
                continue
            original = blocks.get(item["evidence_id"], "")
            ranges = [(ref["start"], ref["end"]) for ref in references or []
                      if ref["evidence_id"] == item["evidence_id"]]
            if region:
                _, left, right = region.split(":")
                ranges = [(int(left), int(right))]
            if "start" in item or "end" in item:
                ranges = [(0, len(original))]
            if not ranges:
                ranges = [(0, len(original))]
            candidates = set()
            for left, right in ranges:
                try:
                    if selected and "start" not in item and "end" not in item:
                        start = unique_quantity_start(original[left:right], selected)
                        a, b = ((start, start + len(selected)) if start is not None
                                else self.locate_source(original[left:right], selected))
                        left, right = left + a, left + b
                    candidates.add(locate_quantity(original, item, left, right,
                                                   block=(block_records or {}).get(item["evidence_id"])))
                except ValueError:
                    continue
            if len(candidates) != 1:
                if not candidates and "start" not in item and "end" not in item:
                    block = (block_records or {}).get(item["evidence_id"], {})
                    try:
                        if (block.get("locator") or {}).get("kind") == "pdf_page" and number["operation"] == "direct":
                            # 仅在审阅者所选支持引文与量值选区的交集内回查表头和数据行。
                            viewed = [(max(left, ref["start"]), min(right, ref["end"]))
                                      for left, right in ranges for ref in references or []
                                      if ref["evidence_id"] == item["evidence_id"] and ref["relation"] == "supports"]
                            anchor = compile_pdf_year_quantity(block, item, viewed, selected,
                                                               body[claim_start:reported["start"]])
                            if anchor:
                                item.update(anchor)
                                continue
                        item.update(compile_cell_quantity(block, item))
                        continue
                    except ValueError:
                        pass
                raise AnchorError(f"来源量值 {item['value']} {item['unit']} 在证据 {item['evidence_id']} 中无法唯一对应。"
                                  "请核对值与单位，或用 literal、passage_id、准确坐标缩小到当前主张的依据。")
            at, end = candidates.pop()
            item.update(start=at, end=end)

    def locate_exact(self, body: str, quote: str, supplied: int) -> int:
        """已有位置必须精确匹配，仅在引文唯一出现时自动修正位置。"""
        if quote and supplied >= 0 and body.startswith(quote, supplied):
            return supplied
        offset = body.find(quote)
        if not quote or offset < 0 or body.find(quote, offset + 1) >= 0:
            raise AnchorError(f"片段【{quote[:140]}】无法在当前正文唯一定位，请选择 body_segments 中的 segment_id，"
                              "或逐字复制当前段落中的连续文字。")
        return offset

    def locate_source(self, body: str, quote: str, supplied: int = -1) -> tuple[int, int]:
        """仅容许排版空白差异，唯一匹配后恢复原始字符范围与实际引文。"""
        try:
            start = self.locate_exact(body, quote, supplied)
            return start, start + len(quote)
        except AnchorError:
            # 不做语义近似。忽略空白后必须仍是同一串字符，且只出现一次。
            positions = [at for at, char in enumerate(body) if not char.isspace()]
            normalized = "".join(body[at] for at in positions)
            selected = "".join(quote.split())
            at = normalized.find(selected)
            if selected and at >= 0 and normalized.find(selected, at + 1) < 0:
                return positions[at], positions[at + len(selected) - 1] + 1
            raise AnchorError(f"原文中无法唯一定位所选片段【{quote[:180]}】。请从 read_evidence 的同一个 passage "
                              "复制连续原文，不要拼接跨栏文字或改写引文。") from None

    async def supplement_gap(self, task_id: str, packet: dict, gap: SourceGap) -> int:
        """仅从缺少的原件补读尚未展示的内容。保留本次已选依据，模型仍需判断材料支持的具体事实。"""
        data = packet["data"]
        topic = data.get("topic") or {}
        plan = (data.get("research") or {}).get("plan", {})
        questions = topic.get("questions") or (topic_questions(plan, gap.chapter_id) if plan else [])
        title = next((c["title"] for c in plan.get("chapters", []) if c["chapter_id"] == gap.chapter_id), "")
        query = " ".join([topic.get("title", title), *(q["question"] for q in questions)])
        sources = [s["source_id"] for s in data.get("sources", []) if s["name"] in gap.files]
        if not sources:
            # 旧修订包可能只有文件名。保留原来的补查反馈，不将无范围的检索扩展至所有材料。
            return 0
        excerpts = data.setdefault("excerpts", [])
        seen = {item["evidence_id"] for item in excerpts}
        extra = await asyncio.to_thread(self.bridge.open_excerpts, task_id, packet["packet_id"], query, sources,
                                        seen, limit=max(3, len(sources)), only_preferred=True)
        excerpts.extend(extra)
        return len(extra)

    def defer_audit_repair(self, task_id: str, packet: dict, status: dict) -> dict | None:
        """额外补查耗尽时保留当前正式审阅及其问题，不能跳过首次审阅或把失败登记为通过。"""
        if (packet["kind"] != "forward" or not packet["data"].get("audit_repair")
                or status.get("kind") != "revision" or not any(
                    item.get("target") == packet["target"] for item in status.get("problems", []))):
            return None
        # select_work 已按修订号记录本次补查。下一步仍会读到原异议，需改稿或保留审阅稿。
        self.store.event(task_id, "audit_repair_deferred", "补查未形成有效判断，保留原审阅问题交回修订",
                         packet_kind="forward", target=packet["target"], packet_id=packet["packet_id"],
                         error_type="invalid_model_output")
        return {"packet": None, "audit_drafts": []}

    async def execute_packet(self, state: ResearchState) -> dict:
        """按工作包幂等登记，长文各章独立运行并在图中保存草稿。"""
        task_id, packet = state["task_id"], state["packet"]
        task = self.store.get(task_id)
        if task["status"] != "running":
            raise ControlStop()
        status = await asyncio.to_thread(self.bridge.status, task_id)
        if status["revision"] != packet["revision"]:
            # 提交已成功但进程在图检查点前退出时，以领域数据库为恢复依据。
            if state.get("manual_request"):
                _, saved_packet = await asyncio.to_thread(self.bridge.report_identity, task_id)
                if saved_packet == packet["packet_id"]:
                    self.store.update(task_id, manual_consumed=state["manual_request"])
            self.store.event(task_id, "packet_reconciled", "已从登记成果恢复执行点", packet_id=packet["packet_id"])
            return {"packet": None, "manual_request": None, "chapter_drafts": []}
        working = copy.deepcopy(packet)
        data = working["data"]
        progress = state.get("research_progress")
        if packet["kind"] == "research" and (progress or needs_topics(data)):
            data["research_stage"] = "topic" if progress else "outline"
            if progress:
                data["topic"] = topic_scope(progress)
        manual_scope = task.get("revision_scope") if state.get("manual_request") else None
        if manual_scope:
            scope_manual(working["data"], manual_scope, self.chapter_chars)
            # 只读工具负责登记实际呈现过的原文；建议关联的证据不会自动变成支持关系。
            related = []
            for eid in manual_scope["evidence_ids"]:
                record = await asyncio.to_thread(self.bridge.read, task_id, eid, packet_id=packet["packet_id"], limit=1200)
                related.append({"evidence_id": eid, "text": record.get("text", "")})
            working["data"]["suggested_evidence"] = related
        drafts = list(state.get("chapter_drafts", []))
        audit_drafts = list(state.get("audit_drafts", []))
        review_ranges = []
        if packet["kind"] == "forward":
            paragraph = packet["data"]["paragraph"]
            citations = sorted(paragraph["citations"], key=lambda cite: cite["start"])
            group_size = self.review_batch_size(paragraph)
            if state.get("review_group_size") != group_size:
                # 分片策略改变时重读本段，已正式登记的其他段落继续复用。
                audit_drafts = []
            if len(citations) > group_size:
                # 以完整引文为界，普通段落一次审阅，多来源或超长段落分开核查。
                left = 0
                for at in range(0, len(citations), group_size):
                    last = citations[min(at + group_size - 1, len(citations) - 1)]
                    right = last["start"] + len(last["text"]) if at + group_size < len(citations) else len(paragraph["text"])
                    review_ranges.append((left, right))
                    left = right
                audit_drafts = review_prefix(audit_drafts, paragraph["text"])
                left, right = review_ranges[len(audit_drafts)]
                selected = working["data"]["paragraph"]
                # 分片中的引文序号与整段不同，按通常流程逐条重新核对。
                working["data"].pop("recheck_citations", None)
                selected["text"] = paragraph["text"][left:right]
                selected["citations"] = [{**cite, "start": cite["start"] - left} for cite in citations
                                         if left <= cite["start"] < right]
                if repair := working["data"].get("audit_repair"):
                    repair["focus"] = [entry for entry in repair.get("focus", []) if entry["quote"] in selected["text"]]
                    wanted = {paragraph["citations"][i - 1]["start"] for i in repair["check_citations"]}
                    repair["check_citations"] = [idx for idx, cite in enumerate(selected["citations"], 1)
                                                 if cite["start"] + left in wanted]
                evidence_ids = {eid for cite in selected["citations"] for eid in cite["evidence_ids"]}
                working["data"]["evidence"] = [entry for entry in working["data"].get("evidence", [])
                                               if entry["evidence_id"] in evidence_ids]
                working["data"]["review_scope"] = {"index": len(audit_drafts), "start": left, "end": right,
                                                    "total": len(review_ranges), "group_size": group_size}
        chapter_plan = []
        chapter_index = len(drafts)
        batches = []
        rules, valid_evidence = [], {}

        def gaps(chapter):
            """合稿前逐章定位缺少的必引文件，写作与修订都不能漏检。"""
            return chapter_citation_gaps(chapter, rules, valid_evidence)

        if packet["kind"] == "report" and not state.get("manual_request"):
            batches = revision_batches(working["data"])
            rules = working["data"].get("chapter_requirements", [])
            initial = not working["data"].get("current_report") and working["data"]["task"]["min_length"] > 2000
            if initial or batches and (rules or working["data"].get("requirements")):
                corpus = await asyncio.to_thread(self.bridge.corpus, task_id)
                valid_evidence = {block["block_id"]: source["name"] for source in corpus["sources"]
                                  if source["role"] == "reference" for block in source["blocks"] if block["text"].strip()}
        if batches:
            # 从旧检查点继续写作时补读要求，不追溯改写已经登记的报告和审阅。
            report = working["data"]["current_report"]
            if "chapter_requirements" not in working["data"] and working["data"].get("requirements"):
                rules = chapter_source_rules(corpus, report["chapters"])
                working["data"]["chapter_requirements"] = rules
            chapter_index = next((i for i, chapter in enumerate(drafts) if gaps(chapter)), len(drafts))
            batch = batches[chapter_index]
            actions = state.get("repair_actions", [])
            if len(actions) == len(packet["data"]["issues"]):
                state = {**state, "repair_actions": [actions[i] for i in batch[1]]}
            scope_revision(working["data"], batch, self.chapter_chars)
            if missing := gaps(batch[0]):
                working["data"]["revision_scope"]["missing_sources"] = missing
        if packet["kind"] == "report" and not packet["data"].get("current_report"):
            research = packet["data"].get("research") or {}
            chapter_plan = (packet["data"]["task"].get("chapters") or research.get("plan", {}).get("chapters") or [])
            if packet["data"]["task"]["min_length"] <= 2000 or len(chapter_plan) <= 1:
                chapter_plan = []
            if chapter_plan:
                # 旧检查点里的分章草稿尚未登记，先去掉重复的手写来源，再按净正文复核篇幅。
                if drafts:
                    drafts = copy.deepcopy(drafts)
                    labels = CitationLabels(corpus, resolve_id=MaterialIds(working["data"].get("sources", [])).resolve)
                    for draft in drafts:
                        for paragraph in draft["paragraphs"]:
                            labels.clean_draft(paragraph)
                required_chars = ceil(packet["data"]["task"]["min_length"] / len(chapter_plan)) + 80
                chapter_index = next((at for at, chapter in enumerate(drafts)
                                      if self.chapter_chars(chapter) < required_chars or gaps(chapter) or any(
                                          eid not in valid_evidence for paragraph in chapter["paragraphs"]
                                          for cite in paragraph["citations"] for eid in cite["evidence_ids"])), len(drafts))
                chapter = chapter_plan[chapter_index]
                working["data"]["chapter_requirements"] = [rule for rule in rules
                                                            if rule["chapter_id"] == chapter["chapter_id"]]
                working["data"]["writing_scope"] = {**chapter,
                    "min_chars": required_chars}
                if chapter_index < len(drafts):
                    working["data"]["previous_chapter"] = drafts[chapter_index]
                question_ids = {question["id"] for question in research["plan"]["questions"]
                                if question.get("chapter_id") == chapter["chapter_id"]}
                # 保留本章认识及研究计划，其余章节认识不进入当前写作上下文。
                findings = [finding for finding in research["findings"] if finding["question_id"] in question_ids]
                working["data"]["research"]["findings"] = findings
        if reading := select_reading(data, packet["kind"], progress):
            query, preferred, excluded = reading
            excerpts = await asyncio.to_thread(self.bridge.open_excerpts, task_id, packet["packet_id"],
                                               query, preferred, excluded, context_chars=12500 if data.get("topic") else 0,
                                               cited_chars=16000 if packet["kind"] == "reverse" else 0)
            if excluded and not excerpts:
                # 单一来源的全部正文已被引用，仍需打开实际引用的原件核对上下文。
                excerpts = await asyncio.to_thread(self.bridge.open_excerpts, task_id, packet["packet_id"],
                                                   query, preferred or [s["source_id"] for s in data["sources"]])
            data["excerpts"] = excerpts
            self.store.event(task_id, "sources_opened", "已打开本次核对所需原文", packet_kind=packet["kind"],
                             target=data.get("topic", data.get("revision_scope", {})).get("chapter_id", packet["target"]),
                             summary={"candidate_count": len(excerpts)})
        working["lookup_limit"] = lookup_allowance(task, status, progress, data, len(drafts))
        if data.get("research_stage") == "outline" and not data.get("requirements_more"):
            # 计划仅需材料目录和委托要求，详细查证交给各章工作包。
            working["lookup_limit"] = 2
        if working["lookup_limit"] is not None:
            working["lookup_limit"] = min(EVIDENCE_TURNS[packet["kind"]], working["lookup_limit"])
            if data.get("revision_scope"):
                working["lookup_limit"] = min(2, working["lookup_limit"])
            if review := data.get("review_plan"):
                # 旧检查点或分片续审也只呈现一份最新额度，避免提示与实际可用次数冲突。
                review["lookup_turns"] = min(working["lookup_limit"], review["lookup_turns"])
        correction = ""
        previous_result = None
        for round_no in range(3):
            try:
                answer = await self.run_agent(state, working, task, correction, round_no, previous_result)
                previous_result = copy.deepcopy(answer)
                if self.store.get(task_id)["status"] != "running":
                    raise ControlStop()
                if data.get("research_stage") == "outline":
                    corpus = await asyncio.to_thread(self.bridge.corpus, task_id)
                    try:
                        planned = start_topics(answer["plan"], data["task"], corpus)
                    except ValueError as error:
                        raise AnchorError(str(error)) from error
                    self.store.event(task_id, "research_planned", "问题与目录已核对，开始分主题取证",
                                     summary={"total": len(planned["plan"]["chapters"])})
                    return {"research_progress": planned}
                await self.bind_anchors(task_id, working, answer)
                if data.get("research_stage") == "topic":
                    corpus = await asyncio.to_thread(self.bridge.corpus, task_id)
                    names = {b["block_id"]: src["name"] for src in corpus["sources"]
                             if src["role"] == "reference" for b in src["blocks"]}
                    try:
                        completed = finish_topic(progress, data["topic"], answer["findings"], names)
                    except SourceGap:
                        raise
                    except ValueError as error:
                        raise AnchorError(str(error)) from error
                    total = len(completed["plan"]["chapters"])
                    self.store.event(task_id, "topic_researched", "本章取证完成", target=data["topic"]["chapter_id"],
                                     summary={"completed": completed["next"], "total": total})
                    if completed["next"] < total:
                        return {"research_progress": completed}
                    answer = {"plan": copy.deepcopy(completed["plan"]), "findings": completed["findings"]}
                    # 规划选材只是起点，补查发现的其他来源也要进入最终研究范围。
                    await self.bind_anchors(task_id, working, answer)
                if manual_scope:
                    try:
                        answer["report"] = merge_manual(packet["data"]["current_report"], answer["report"], manual_scope)
                    except ValueError as error:
                        raise AnchorError(str(error)) from error
                if batches:
                    revised = answer["report"]["chapters"][0]
                    if missing := gaps(revised):
                        raise SourceGap(missing)
                    # 空更新不会消耗正文修订轮次，必须在本包内有限补正，避免循环领取同一问题。
                    if revised == batch[0]:
                        raise AnchorError("本章未发生变化。请按审阅意见修改相关段落、引文或研究关联后提交。")
                    assigned = revised["chapter_id"]
                    original = packet["data"]["current_report"]
                    others = {p["paragraph_id"] for c in [*original["chapters"], *drafts]
                              if c["chapter_id"] != assigned for p in c["paragraphs"]}
                    if any(p["paragraph_id"] in others for p in revised["paragraphs"]):
                        raise AnchorError("段落编号已属于其他章节，不能跨章修改")
                    research = packet["data"].get("research")
                    if research:
                        valid = {f["id"] for f in research["findings"]}
                        if any(set(p["finding_ids"]) - valid for p in revised["paragraphs"]):
                            raise AnchorError("请使用研究认识中已登记的 finding_ids")
                    minimum = working["data"]["revision_scope"]["min_chars"]
                    if self.chapter_chars(revised) < minimum:
                        raise AnchorError(f"本章修订后不足 {minimum} 个正文汉字。请保留原有依据和必要的限定。")
                    assembled = [*drafts[:chapter_index], revised, *drafts[chapter_index + 1:]]
                    if len(assembled) < len(batches):
                        self.store.event(task_id, "chapter_drafted", "本章修订已保存，合稿后统一复审", target=assigned,
                                         summary={"completed": len(assembled), "total": len(batches)})
                        return {"chapter_drafts": assembled}
                    # 所有受影响章准备好后才提交一次，未选中章节逐字复用。
                    replacements = {chapter["chapter_id"]: chapter for chapter in assembled}
                    answer["report"] = {**original, "chapters": [
                        replacements.get(c["chapter_id"], c) for c in original["chapters"]]}
                if review_ranges:
                    left, _ = review_ranges[len(audit_drafts)]
                    assembled_audits = audit_drafts + [offset_review(answer, left)]
                    if len(assembled_audits) < len(review_ranges):
                        self.store.event(task_id, "audit_part_saved", "正文片段审阅已保存", target=packet["target"],
                                         summary={"completed": len(assembled_audits), "total": len(review_ranges)})
                        return {"audit_drafts": assembled_audits, "review_group_size": group_size}
                    answer["claims"] = [claim for item in assembled_audits for claim in item["claims"]]
                    answer["reason"] = "；".join(item["reason"] for item in assembled_audits)
                if chapter_plan:
                    chapters = answer["report"]["chapters"]
                    expected = chapter_plan[chapter_index]
                    if len(chapters) != 1 or chapters[0]["chapter_id"] != expected["chapter_id"]:
                        raise AnchorError("本次只提交指定章节，保持 chapter_id 与章节标题")
                    chapters[0]["title"] = expected["title"]
                    if missing := gaps(chapters[0]):
                        raise SourceGap(missing)
                    actual = self.chapter_chars(chapters[0])
                    required = working["data"]["writing_scope"]["min_chars"]
                    if actual < required:
                        raise AnchorError(f"当前章正文为 {actual} 汉字，要求至少 {required} 汉字，还差 {required - actual}。"
                                          "请在 previous_result 的本章中补充有原文依据的解释、比较与适用边界。英文、数字、标点和标题不计入。")
                    assembled = list(drafts)
                    if chapter_index < len(assembled):
                        assembled[chapter_index] = chapters[0]
                    else:
                        assembled.extend(chapters)
                    if len(assembled) < len(chapter_plan):
                        self.store.event(task_id, "chapter_drafted", "章节草稿已保存", target=expected["chapter_id"],
                                         summary={"completed": len(assembled), "total": len(chapter_plan)})
                        return {"chapter_drafts": assembled}
                    answer["report"] = {"title": task["title"], "chapters": assembled}
                payload = {"contract_version": "1.0", "packet_id": packet["packet_id"], "result": answer}
                operation = (self.bridge.save_research if packet["kind"] == "research" else
                             self.bridge.save_report if packet["kind"] == "report" else self.bridge.submit_audit)
                result = await self.commit(operation, task_id, payload)
                break
            except SourceGap as gap:
                if round_no == 2:
                    raise
                count = await self.supplement_gap(task_id, working, gap)
                self.store.event(task_id, "packet_retry", "补查本章指定材料", target=gap.chapter_id,
                                 error_type="missing_evidence", packet_kind=packet["kind"], attempt=round_no + 1,
                                 summary={"candidate_count": count})
                correction = (f"{gap}已补读 {count} 段候选原文。核对 excerpts，必要时检索该文件；"
                              "保留 previous_result 中有效的部分，补入原件直接支持的事实。"
                              "若指标不同，分开说明适用范围，不能把相邻话题、表头或书名当作数据。")
            except (MissingResult, GraphRecursionError) as error:
                if round_no == 2:
                    if deferred := self.defer_audit_repair(task_id, packet, status):
                        return deferred
                    if isinstance(error, MissingResult) and error.previous is not None:
                        raise MissingResult("工作包的结构化字段补正后仍未通过校验") from error
                    raise
                self.store.event(task_id, "packet_retry", "工作包的结构化结果无效", error_type="invalid_model_output",
                                 packet_kind=packet["kind"], attempt=round_no + 1)
                if isinstance(error, MissingResult) and error.previous is not None:
                    previous_result = error.previous
                correction = (str(error) if isinstance(error, MissingResult) else "请立即提交完整的结构化结果。")
            except ValueError as error:
                code = getattr(error, "code", None)
                if code == "revision_budget_exhausted":
                    raise BudgetStop("正文修订轮次已用完") from error
                if code not in {"anchor_invalid", "invalid_skill_payload", "reverse_evidence_missing", "skill_rejected",
                                "invalid_research_payload", "research_rejected"}:
                    raise
                if round_no == 2:
                    if deferred := self.defer_audit_repair(task_id, packet, status):
                        return deferred
                    raise MissingResult("工作包补正后仍未登记：" + str(error)) from error
                self.store.event(task_id, "packet_retry", "科研结果需要格式补正", error_type=code,
                                 packet_kind=packet["kind"], attempt=round_no + 1)
                correction = str(error) + "。请在 previous_result 上定点补正此问题，保留其余有效内容。需要时才重新读取对应原文。"
                if packet["kind"] == "report":
                    correction += "如果稿件未满足篇幅，补充有原文依据的限定条件，确保纯汉字数达到下限。"
        if state.get("manual_request"):
            self.store.update(task_id, manual_consumed=state["manual_request"])
        self.store.event(task_id, "packet_saved", "科研成果已登记", packet_kind=packet["kind"],
                         target=packet["target"], revision=result.get("revision"), packet_id=packet["packet_id"])
        return {"packet": None, "manual_request": None, "research_progress": None,
                "chapter_drafts": [], "audit_drafts": [], "repair_actions": []}

    @staticmethod
    def review_batch_size(paragraph: dict) -> int:
        """按来源数和待核查分句数估算审阅负担，多个事实引用同一原文时也应分批。"""
        cited = paragraph["citations"]
        if len(cited) < 2:
            return 1
        sources = {eid for cite in cited for eid in cite["evidence_ids"]}
        segments, _ = ResearchRunner.body_segments(paragraph)
        # 仅沿引文边界拆分。短而简单的段落保留上下文，复杂段落每次约核对四项。
        load = max(len(sources), len(segments))
        return len(cited) if load <= 6 else max(1, min(4, len(cited) * 4 // load))

    @staticmethod
    def chapter_chars(chapter: dict) -> int:
        """按任务的汉字口径在保存章节前核实篇幅，避免最后一章承担前文缺口。"""
        return sum(len(re.findall(r"[\u3400-\u9fff]", paragraph["text"]))
                   for paragraph in chapter["paragraphs"] if paragraph["role"] == "body")

    async def commit(self, operation, *args, **kwargs):
        """关停或超时前等待已开始的有限写入完成，保持单写者约束。"""
        job = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            await asyncio.gather(job, return_exceptions=True)
            raise

    async def deliver(self, state: ResearchState) -> dict:
        """内容与 Word 回读通过即交付，版面核验由独立 API 执行。"""
        task_id = state["task_id"]
        gate = await asyncio.to_thread(self.bridge.assess, task_id)
        passed = gate["content_passed"] and all(item["code"] != "serial_review" for item in gate.get("warnings", []))
        self.store.event(task_id, "quality_gate", "已核对内容与独立审阅门控", passed=passed,
                         error_count=len(gate.get("errors", [])))
        if not passed:
            return await self.incomplete(task_id, "科研质量门控未通过")
        if self.store.get(task_id)["status"] != "running":
            raise ControlStop()
        output = await self.commit(self.bridge.export_word, task_id)
        revision = output["revision"]
        passed = output.get("readback", {}).get("passed", False)
        self.store.event(task_id, "delivery_checked", "报告已交付" if passed else "Word 回读未通过",
                         revision=revision, passed=passed)
        return {"outcome": "completed" if passed else "review",
                "details": {"interrupt": None, "resume_input": None, "stage": "delivery", "error": None}}

    async def incomplete(self, task_id: str, reason: str) -> dict:
        """保留阶段成果，已有可回读稿件时发布审阅稿。"""
        report = await asyncio.to_thread(self.bridge.artifact, task_id, kind="report")
        if report.get("data"):
            try:
                await self.commit(self.bridge.export_word, task_id, True)
                return {"outcome": "review", "details": {"stage": "review_delivery", "error": reason}}
            except (ValueError, RuntimeError):
                pass
        return {"outcome": "incomplete", "details": {"error": reason}}

    async def execute(self, task_id: str) -> tuple[str, dict]:
        """恢复图线程和人工事件，将运行结果交还持久 Worker。"""
        task = self.store.get(task_id)
        settings = task.get("run_settings") or {key: value for key, value in self.store.settings().items()
                                                if key != "configured"}
        if task.get("run_settings") is None:
            self.store.update(task_id, run_settings=settings)
        if not self.store.api_key() and self.model_factory is create_deepseek_model:
            return "failed", {"error": "请先配置 DeepSeek API Key", "error_type": "missing_credential"}
        # 主动修订有独立 Run，避免把新修订投递到旧稿的人工中断。
        thread_id = (f"{task['thread_id']}-{task['run_id']}" if task.get("revision_request_id") else task["thread_id"]) + "-native-1"
        if task.get("research_runtime") != "native-1":
            # 旧 Skill 图中的中断不直接重放，新图从已提交研究、正文和审阅恢复。
            self.store.update(task_id, research_runtime="native-1", interrupt=None, resume_input=None)
            self.store.event(task_id, "execution_rebuilt", "已按现有科研成果建立原生执行点")
        config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 1600}
        started, elapsed = monotonic(), task.get("active_seconds", 0)
        self.timing[task_id] = (started, elapsed)
        try:
            with tracing_context(enabled=False):
                saved = await self.graph.aget_state(config)
                if saved.interrupts:
                    if not task.get("resume_input"):
                        return "waiting_human", {"interrupt": saved.interrupts[0].value}
                    input_value = Command(resume=task["resume_input"])
                elif saved.next:
                    # 直接续跑工作包会跳过 select_work，需要恢复实际阶段，避免仍显示上次的审阅稿交付。
                    packet = saved.values.get("packet")
                    if packet and task.get("stage") == "review_delivery":
                        stage = {"report": "revision" if packet["data"].get("current_report") else "writing",
                                 "research": "topics"}.get(packet["kind"], "audit")
                        self.store.update(task_id, stage=stage)
                    input_value = None
                else:
                    input_value = {"task_id": task_id, "packet": None, "manual_request": None,
                                   "details": {}, "outcome": ""}
                # 独立评测可明确取消累计时限。单次网络超时、主动暂停和取消仍然生效。
                limit = settings["max_seconds"]
                remaining = None if limit is None else max(0.01, limit - elapsed)
                value = await asyncio.wait_for(self.graph.ainvoke(input_value, config, durability="sync"), remaining)
            if value.get("__interrupt__"):
                return "waiting_human", {"interrupt": value["__interrupt__"][0].value, "stage": "delivery"}
            return value["outcome"], value["details"]
        except ControlStop:
            return "paused", {}
        except QuotaStop as error:
            # 个人补额或调整单项预算后沿用原检查点，不能被识别为通用模型错误而自动重试。
            self.store.event(task_id, "run_limited", str(error), error_type=error.kind)
            return "paused", {"error": str(error), "error_type": "quota_" + error.kind,
                              "required_tokens": error.required}
        except SourceGap as gap:
            self.store.event(task_id, "run_limited", "补查后仍缺少指定原件的支持", target=gap.chapter_id,
                             error_type="missing_evidence")
            value = await self.incomplete(task_id, f"{gap}请核对材料或引用要求，再从已保存的章节继续。")
            value["details"]["error_type"] = "missing_evidence"
            return value["outcome"], value["details"]
        except (BudgetStop, TimeoutError, GraphRecursionError, MissingResult) as error:
            reason = (str(error) if isinstance(error, (BudgetStop, MissingResult)) and str(error)
                      else "任务执行超时或步数耗尽，请从已有成果继续")
            self.store.event(task_id, "run_limited", "任务到达运行限制", error_type=type(error).__name__)
            value = await self.incomplete(task_id, reason)
            value["details"]["error_type"] = type(error).__name__
            return value["outcome"], value["details"]
        except Exception as error:
            error_type = type(error).__name__
            self.store.event(task_id, "failed", "科研运行中止", error_type=error_type)
            message = ("DeepSeek 凭证不可用，请更新后重试" if getattr(error, "status_code", None) in {401, 403}
                       or "Authentication" in error_type else "科研运行失败，请查看执行记录后重试")
            return "failed", {"error": message, "error_type": error_type}
        finally:
            self.timing.pop(task_id, None)
            self.store.update(task_id, active_seconds=elapsed + monotonic() - started)
