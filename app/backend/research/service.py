"""应用内置科研服务，直接执行材料、证据、审阅及 Word 交付。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from uuid import uuid4

from ..storage import Store, atomic_json, read_json
from .contracts import validate
from .delivery import produce, protected_output, render_docx, review_notice, verify_layout
from .exporter import verify_docx
from .materials import changed_files, indexes, parse, source_position
from .navigation import navigate
from .protocol import apply_submission, check_current, issue_packet, lookup, relative_materials, run_root
from .research_workflow import EvidenceRelationError, audit_problems, build_graph, gate, queue, refresh, remaining_work
from .run_store import RunStore
from .topics import select_excerpts


CONTRACT_VERSION = "1.0"
COMMAND_FIELDS = {
    "next": (),
    "status": (),
    "check": (),
    "packet": ("kind", "target"),
    "read": ("packet_id", "evidence", "offset", "limit"),
    "context": ("packet_id", "evidence", "neighbors"),
    "search": ("packet_id", "source_id", "query", "limit"),
    "navigate": ("source_id", "node_id", "offset", "limit"),
    "artifact": ("kind",),
    "graph": (),
    "events": ("after",),
    "recheck": ("strategy",),
}
COMMAND_HINTS = {
    "init": "请检查要求文件、材料格式及运行目录",
    "packet": "请核对当前工作的阶段和目标",
    "submit": "请核对工作包是否仍是当前版本，以及提交是否符合契约和证据约束",
    "read": "请核对证据编号、工作包及分页参数",
    "context": "请核对证据编号、工作包及原文范围",
    "search": "请核对当前材料范围、工作包、检索词及结果数量",
    "export": "请检查当前稿件和内容门控，未通过时可导出审阅稿",
    "render": "请检查本机 Word 或 LibreOffice 是否可用",
    "verify": "请核对当前 Word、PDF 和逐页检查记录",
}
REPORT_PROBLEMS = {
    "required_chapters": "按指定顺序补齐要求的章节",
    "duplicate_report_id": "去除重复的章节或段落标识",
    "empty_body": "每章都需包含实际正文",
    "minimum_length": "正文尚未达到明确要求的篇幅",
    "missing_finding": "只关联已登记的研究认识",
    "citation_span": "引用片段和字符起点须对应当前正文",
    "citation_evidence": "正文引用须关联当前参考材料的有效证据",
    "required_sources": "按章节要求覆盖指定参考材料",
}


class ResearchError(ValueError):
    """保留可诊断错误码，避免把原始异常带入任务日志。"""

    def __init__(self, code: str, message: str):
        """初始化可供 API 与调度器记录的脱敏错误。"""
        self.code = code
        super().__init__(message)


def _digest(path: Path) -> str:
    """分块计算实际文件字节摘要。"""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class ResearchService:
    """提供任务范围内的科研能力，并维护成果版本、回执与交付。"""

    def __init__(self, store: Store):
        """建立任务互斥锁和按修订复用的只读投影。"""
        self.store = store
        self._guard = threading.Lock()
        self._locks: dict[str, threading.RLock] = {}
        self._snapshots: dict[str, tuple[int, dict]] = {}

    def lock(self, task_id: str) -> threading.RLock:
        """同任务版本操作、交付发布和状态读取使用同一把锁。"""
        with self._guard:
            return self._locks.setdefault(task_id, threading.RLock())

    def _run_dir(self, task_id: str) -> Path:
        """沿用 v5 数据目录，直接兼容已有任务及历史提交。"""
        return self.store.run_dir(task_id) / "v5"

    def initialized(self, task_id: str) -> bool:
        """判断当前任务是否已经创建 v5 数据库。"""
        return (self._run_dir(task_id) / "run.sqlite3").is_file()

    def _call(self, command: str, task_id: str, **parameters: object) -> dict:
        """在当前进程和任务锁内运行领域操作，保留稳定的业务错误分类。"""
        with self.lock(task_id):
            try:
                return self._execute(command, task_id, **parameters)
            except ResearchError:
                raise
            except EvidenceRelationError as error:
                raise ResearchError("invalid_research_payload", error.feedback) from None
            except ValueError as error:
                self._raise_domain_error(command, str(error))

    def _execute(self, command: str, task_id: str, **parameters: object) -> dict:
        """共享事务边界，材料读取、成果登记及视图均使用原生模块。"""
        store = RunStore(self._run_dir(task_id))
        write = command in {"packet", "submit", "recheck"} or (
            command in {"read", "search", "context"} and parameters.get("packet_id") is not None)
        with store.transaction(write=write) as conn:
            revision, state = RunStore.load(conn)
            if command in {"read", "search", "context"}:
                return lookup(command, conn, revision, state, **parameters)
            if command == "packet":
                return issue_packet(conn, revision, state, parameters.get("kind"), parameters.get("target"))
            if command == "submit":
                return apply_submission(parameters["payload"], conn, revision, state)
            if command == "recheck":
                changes = refresh(state, build_graph(state), parameters["strategy"])
                state["strategy"] = parameters["strategy"]
                RunStore.save(conn, revision + 1, state, "recheck", changes)
                return {"contract_version": CONTRACT_VERSION, "revision": revision + 1, "impact": changes}
            if command == "events":
                return {"contract_version": CONTRACT_VERSION, "events": RunStore.events(conn, parameters.get("after", 0))}
        if command == "navigate":
            return navigate(state["corpus"], parameters.get("source_id"), parameters.get("node_id"),
                            parameters.get("offset", 0), parameters.get("limit", 10))
        if command == "graph":
            value = build_graph(state)
            validate("graph", value)
            return value
        if command == "check":
            return check_current(state, store)
        if command == "artifact":
            metadata = {"contract_version": CONTRACT_VERSION, "revision": revision,
                        "problems": gate(state)["errors"], "impact": state["last_impact"],
                        "report_revisions": state["report_revisions"]}
            values = {**{key: state[key] for key in ("task", "corpus", "research", "report", "audits")},
                      "revision": metadata, "claims": [claim for audit in state["audits"].values()
                        if audit["status"] == "current" for claim in audit.get("claims", [])]}
            return {"contract_version": CONTRACT_VERSION, "revision": revision,
                    "kind": parameters["kind"], "data": values[parameters["kind"]]}
        if command in {"export", "render", "verify"}:
            return self._delivery_action(command, store, state, revision, **parameters)
        if command not in {"next", "status"}:
            raise ValueError("科研操作不受支持")
        kind, targets = queue(state)
        result = {"contract_version": CONTRACT_VERSION, "revision": revision,
                  "kind": kind, "target": targets[0] if targets else None, "targets": targets}
        if command == "status":
            result.update(impact=state["last_impact"], gate=gate(state),
                          report_revisions=state["report_revisions"], max_revisions=state["task"].get("max_revisions", 3),
                          problems=audit_problems(state),
                          audits={key: item["status"] for key, item in state["audits"].items()})
            result["remaining_work"] = remaining_work(state, result["problems"])
        return result

    @staticmethod
    def _delivery_action(command: str, store: RunStore, state: dict, revision: int, **parameters) -> dict:
        """本进程导出并回读 Word，只有请求版面预览时才调用本机渲染器。"""
        root = run_root(store, state)
        if command == "render":
            pdf = protected_output(parameters["pdf"], store, root, ".pdf")
            return render_docx(Path(parameters["docx"]).resolve(), pdf, parameters["engine"])
        checks = check_current(state, store)
        if command == "verify":
            if not state["report"]:
                raise ValueError("缺少正式稿")
            docx = Path(parameters["docx"]).resolve()
            artifact = read_json(docx.with_suffix(".delivery.json"), {})
            review = artifact.get("delivery_kind") == "review"
            report = {**state["report"], "schema_version": "4.0"}
            # 历史审阅稿没有状态副标题。仅用新导出器留下的回读标识重建新格式。
            labelled = review and artifact.get("readback", {}).get("delivery_kind") == "review"
            notice = review_notice(report, checks) if labelled else None
            readback = verify_docx(report, state["corpus"], docx, review_info=notice)
            layout_path = Path(parameters["layout"]).resolve() if parameters.get("layout") else None
            layout = read_json(layout_path) if layout_path else None
            if layout:
                validate("layout", layout)
            verified = bool(layout and verify_layout(docx, layout, layout_path.parent))
            accepted = not review and checks["content_passed"] and readback["passed"] and state["task"].get("numeric_verification", True)
            return {"contract_version": CONTRACT_VERSION, "revision": revision, "content_gate": checks,
                    "readback": readback, "layout_verified": verified, "content_accepted": accepted,
                    "final_acceptance": accepted and verified}
        output = protected_output(parameters["output"], store, root, ".docx")
        artifact = produce(state, revision, checks, output, parameters.get("review", False))
        validate("artifact", artifact)
        atomic_json(output.with_suffix(".delivery.json"), artifact)
        return artifact

    @staticmethod
    def _raise_domain_error(command: str, message: str) -> None:
        """从领域错误提取固定分类和安全的字段位置。"""
        if isinstance(message, str):
            if message.startswith("工作包已过期、已提交或不存在"):
                raise ResearchError("stale_packet", "工作包已过期或已提交，请重新领取")
            if message.startswith("反向审阅至少须"):
                raise ResearchError("reverse_evidence_missing", "反向审阅须通过当前工作包读取参考材料原文")
            if message.startswith("修订预算用尽"):
                raise ResearchError("revision_budget_exhausted", "修订预算已用尽，可导出审阅稿")
            for reason in ("分析性归纳须绑定研究认识", "主张关联了不存在的研究认识",
                           "同一正文跨度只能登记一次", "正文复算定位必须处于待审主张跨度内",
                           "证据不存在或不属于参考材料", "原文或正文锚点与实际跨度不一致",
                           "研究问题范围必须是当前参考材料", "研究问题须覆盖任务指定的所有章节",
                           "研究认识缺少有效问题", "研究认识超出已登记问题的材料范围",
                           "研究认识需要至少一条实际原文支持", "支持或有限支持的事实必须绑定支持证据",
                           "有原文反证才能登记冲突", "带引用或明确数量的段落不可提交空主张",
                           "审阅脚印引用了不存在的来源或证据", "同一上下文不可登记为隔离审阅",
                           "审阅者记录的作者上下文与正式稿不符", "证据不存在",
                           "同一引文已重新给出判断，请取消该引文的快捷确认",
                           "只能确认当前工作包中仍可复核的引文", "复核引文已经失效",
                           "原文分页偏移或长度超出范围", "检索来源不属于当前参考材料",
                           "检索要求非空词及 1 至 25 条结果"):
                if message == reason:
                    raise ResearchError("invalid_research_payload", reason)
            if message.startswith("稿件校验未通过："):
                codes = dict.fromkeys(re.findall(r"'code': '([a-z_]+)'", message))
                reasons = [hint for code, hint in REPORT_PROBLEMS.items() if code in codes]
                if reasons:
                    raise ResearchError("invalid_research_payload", "稿件校验未通过：" + "；".join(reasons))
            field = re.match(r"^[A-Za-z]+/(\$[.\[\]A-Za-z_0-9]*?)：", message)
            if field:
                raise ResearchError("invalid_research_payload", f"科研工作包在 {field[1]} 处不符合契约")
        hint = COMMAND_HINTS.get(command, "请检查当前任务与工具参数")
        raise ResearchError("research_rejected", f"科研工具 {command} 执行失败。{hint}")

    def init(self, task_id: str, requirements_name: str | None = None) -> dict:
        """依据已登记材料和任务设置初始化，重试复用同一科研运行。"""
        with self.lock(task_id):
            task = self.store.get(task_id)
            if not self.initialized(task_id):
                requirements = requirements_name if requirements_name is not None else (
                    task.get("requirements_file") or task.get("requirements_name") or "")
                record = {
                    "contract_version": CONTRACT_VERSION,
                    "title": task["title"],
                    "instructions": task["instructions"].strip() or "根据提供的参考材料形成有证据的科研综述。",
                    "min_length": task["min_chars"],
                    "length_unit": "han_characters",
                    "requirement_files": [requirements] if requirements else [],
                    "max_revisions": self.store.settings()["max_revisions"],
                }
                directory = self._run_dir(task_id)
                path = directory / "task.json"
                atomic_json(path, record)
                run = RunStore(directory, create=True)
                validate("task", record)
                material_root = self.store.run_dir(task_id) / "materials"
                corpus = parse(material_root, record.get("requirement_files", []))
                validate("corpus", corpus)
                state = {"task": record, "corpus": corpus, "materials": relative_materials(run, material_root),
                         "run_id": uuid4().hex, "strategy": "incremental", "research": None, "report": None,
                         "research_basis": None, "audits": {}, "report_revisions": 0, "last_impact": {}}
                run.initialize(state)
            corpus = self.corpus(task_id)
            if not any(source["role"] == "reference" and any(block["text"].strip() for block in source["blocks"])
                       for source in corpus["sources"]):
                raise ResearchError("no_readable_reference", "至少需要一份有可读正文的参考材料")
            if task.get("source_count") != len(corpus["sources"]):
                self.store.update(task_id, source_count=len(corpus["sources"]))
            return self._call("status", task_id)

    def corpus(self, task_id: str) -> dict:
        """获取当前材料语料，保留解析限制与原文定位。"""
        if not self.initialized(task_id):
            return {"contract_version": CONTRACT_VERSION, "sources": []}
        return self._call("artifact", task_id, kind="corpus")["data"]

    def open_excerpts(self, task_id: str, packet_id: str, query: str, preferred: list[str],
                      excluded=(), *, limit=8, only_preferred=False, context_chars=0, cited_chars=0) -> list[dict]:
        """一次事务打开本包的候选原文。记录实际读取区间所对应的块，检查点重放不重复计数。"""
        with self.lock(task_id), RunStore(self._run_dir(task_id)).transaction(write=True) as conn:
            revision, state = RunStore.load(conn)
            packet = RunStore.packet(conn, packet_id, revision)
            corpus = state["corpus"]
            if only_preferred:
                corpus = {"sources": [s for s in corpus["sources"] if s["source_id"] in preferred]}
            sources, blocks = indexes(corpus)
            excerpts = []
            for eid, left, right in select_excerpts(corpus, query, preferred, excluded, limit=limit,
                                                    context_chars=context_chars):
                block = blocks[eid]
                text = block["text"]
                excerpts.append({"evidence_id": eid, "source": sources[block["source_id"]]["name"],
                                 **source_position(block), "passage_id": f"span:{left}:{right}",
                                 "text": text[left:right], "total_chars": len(text)})
            # 覆盖审阅同时需要已引的原件和新搜索的反证。按章去重后只打开实际可展示的块。
            if cited_chars:
                for eid in sorted(excluded):
                    block = blocks.get(eid)
                    if not block or block["role"] != "reference":
                        continue
                    text = block["text"]
                    if not text.strip() or len(text) > cited_chars:
                        continue
                    excerpts.append({"evidence_id": eid, **source_position(block), "cited": True, "text": text})
                    cited_chars -= len(text)
            footprint = packet["footprint"]
            for field in ("reads", "evidence_ids"):
                footprint[field] = sorted(set(footprint.get(field, ())) | {r["evidence_id"] for r in excerpts})
            for sid in sources if only_preferred else [None]:
                scope = {"source_id": sid, "query": query}
                if scope not in footprint["scopes"]:
                    footprint["scopes"].append(scope)
            RunStore.trace(conn, packet_id, packet)
            return excerpts

    def evidence_scope(self, task_id: str, packet_id: str) -> list[str]:
        """供宿主回查本包实际呈现过的证据，材料编号纠正也不能越过该范围。"""
        with self.lock(task_id), RunStore(self._run_dir(task_id)).transaction() as connection:
            revision, _ = RunStore.load(connection)
            packet = RunStore.packet(connection, packet_id, revision)
            return list(packet["footprint"]["evidence_ids"])

    def ingest(self, task_id: str, requirements_name: str | None = None) -> dict:
        """解析当前任务材料，已有任务沿用登记的语料及历史修订。"""
        return self.init(task_id, requirements_name)

    def update_sources(self, task_id: str) -> dict:
        """重新解析变更材料，并在同一版本事务中计算受影响审阅。"""
        with self.lock(task_id):
            store = RunStore(self._run_dir(task_id))
            with store.transaction() as conn:
                number, state = RunStore.load(conn)
            root = run_root(store, state)
            corpus = parse(root, state["task"].get("requirement_files", []))
            validate("corpus", corpus)
            with store.transaction(write=True) as conn:
                revision, state = RunStore.load(conn)
                if revision != number:
                    raise ResearchError("sources_retry", "解析时成果已变化，请重新解析")
                if changed_files(root, corpus):
                    raise ResearchError("sources_retry", "解析后原材料已变化，请重新解析")
                previous = build_graph(state)
                state["corpus"] = corpus
                change = refresh(state, previous)
                RunStore.save(conn, revision + 1, state, "sources_updated", change)
            return {"contract_version": CONTRACT_VERSION, "revision": revision + 1, "impact": change}

    def status(self, task_id: str) -> dict:
        """返回科研成果的当前状态，后续执行由宿主图决定。"""
        return self._call("status", task_id)

    def report_identity(self, task_id: str) -> tuple[int | None, str | None]:
        """恢复用户修订时按真实正文事件核对工作包，审阅和授权事件不产生新稿。"""
        with self.lock(task_id), RunStore(self._run_dir(task_id)).transaction() as conn:
            row = conn.execute("SELECT revision,body FROM events WHERE kind='submitted_report' "
                               "ORDER BY sequence DESC LIMIT 1").fetchone()
        return (row[0], json.loads(row[1]).get("packet_id")) if row else (None, None)

    def authorize_revision(self, task_id: str, request_id: str) -> int:
        """为一次用户主动修订保留一轮机会，同一请求恢复时不重复增加。"""
        if not isinstance(request_id, str) or not request_id or len(request_id) > 128:
            raise ValueError("用户修订请求编号无效")
        with self.lock(task_id):
            store = RunStore(self._run_dir(task_id))
            with store.transaction(write=True) as conn:
                revision, state = RunStore.load(conn)
                limit = state["task"].get("max_revisions", 3)
                authorizations = state.setdefault("revision_authorizations", {})
                if request_id in authorizations:
                    return limit
                used = state["report_revisions"]
                granted = used >= limit
                if granted:
                    limit = used + 1
                    state["task"]["max_revisions"] = limit
                # 未耗尽时也记录请求，防止同一请求在恢复后再次触发预算扩充。
                authorizations[request_id] = {"max_revisions": limit, "granted": granted}
                RunStore.save(conn, revision + 1, state, "revision_authorized", {
                    "request_id": request_id, "max_revisions": limit, "granted": granted,
                })
                return limit

    def packet(self, task_id: str, kind: str | None = None, target: str | None = None) -> dict:
        """领取绑定当前成果修订的研究、写作或审阅工作包。"""
        return self.invoke("packet", task_id, kind=kind, target=target)

    def artifact(self, task_id: str, kind: str) -> dict:
        """读取已登记产物，保留产物对应的修订号。"""
        return self.invoke("artifact", task_id, kind=kind)

    def read(self, task_id: str, evidence: str, *, packet_id: str | None = None,
             offset: int = 0, limit: int = 12000) -> dict:
        """分页读取实际原文，并为当前工作包记录取证范围。"""
        return self.invoke("read", task_id, evidence=evidence, packet_id=packet_id, offset=offset, limit=limit)

    def search(self, task_id: str, query: str, *, source_id: str | None = None,
               packet_id: str | None = None, limit: int = 10) -> dict:
        """在当前任务的参考材料内检索，返回可回查的证据标识。"""
        return self.invoke("search", task_id, query=query, source_id=source_id, packet_id=packet_id, limit=limit)

    def context(self, task_id: str, evidence: str, *, packet_id: str | None = None, neighbors: int = 1) -> dict:
        """读取同一证据的表头、单位与邻近上下文。"""
        return self.invoke("context", task_id, evidence=evidence, packet_id=packet_id, neighbors=neighbors)

    def navigate(self, task_id: str, *, source_id: str | None = None, node_id: str | None = None,
                 offset: int = 0, limit: int = 10) -> dict:
        """分页浏览材料结构，无需模型重新生成原件地图。"""
        return self.invoke("navigate", task_id, source_id=source_id, node_id=node_id, offset=offset, limit=limit)

    def assess(self, task_id: str) -> dict:
        """核对内容、独立审阅和原材料版本，返回可操作问题。"""
        return self._call("check", task_id)

    def _save(self, task_id: str, payload: dict, allowed_kinds: set[str]) -> dict:
        """在单写锁内检查工作类型，避免将审阅结果登记为正文。"""
        with self.lock(task_id):
            receipt = self._submission_receipt(task_id, payload.get("packet_id", ""))
            if receipt is not None:
                kind = receipt["registered"]
            else:
                store = RunStore(self._run_dir(task_id))
                with store.transaction() as conn:
                    revision, _ = RunStore.load(conn)
                    kind = RunStore.packet(conn, payload.get("packet_id"), revision)["kind"]
            if kind not in allowed_kinds:
                raise ResearchError("wrong_work_kind", "当前成果类型与工作包不一致")
            return self._submit(task_id, payload)

    def save_research(self, task_id: str, payload: dict) -> dict:
        """登记研究问题、研究认识及原文关联，复用提交回执。"""
        return self._save(task_id, payload, {"research"})

    def submit(self, task_id: str, payload: dict) -> dict:
        """按工作包登记成果，兼容恢复旧运行时的统一提交入口。"""
        return self.invoke("submit", task_id, payload=payload)

    def save_report(self, task_id: str, payload: dict) -> dict:
        """登记宿主合并后的完整报告，只使变更相关审阅失效。"""
        return self._save(task_id, payload, {"report"})

    def submit_audit(self, task_id: str, payload: dict) -> dict:
        """登记独立审阅并执行引用、数字及单位核验。"""
        return self._save(task_id, payload, {"forward", "reverse", "global"})

    def export_word(self, task_id: str, review: bool = False) -> dict:
        """生成与当前修订绑定的 Word，内容通过后直接交付。"""
        return self.publish(task_id, review=review)

    def invoke(self, command: str, task_id: str, **parameters: object) -> dict:
        """只允许任务范围内的结构化命令，工具不能提供输入或输出路径。"""
        with self.lock(task_id):
            if command == "submit" and set(parameters) == {"payload"} and isinstance(parameters["payload"], dict):
                return self._submit(task_id, parameters["payload"])
            allowed = COMMAND_FIELDS.get(command)
            if allowed is None or not parameters.keys() <= set(allowed):
                raise ValueError("科研工具或参数不受支持")
            for key in allowed:
                value = parameters.get(key)
                if value is not None:
                    if type(value) not in {int, str} or isinstance(value, str) and len(value) > 16000:
                        raise ValueError("科研工具参数无效")
            result = self._call(command, task_id, **{key: value for key, value in parameters.items() if value is not None})
            if command == "events":
                # 原始事件包含整个报告和审阅内容，执行轨迹只消费编号与类型。
                result["events"] = [{key: event[key] for key in ("sequence", "revision", "time", "kind")}
                                    for event in result["events"]]
            return result

    def _submit(self, task_id: str, payload: dict) -> dict:
        """用相同工作包和相同载荷恢复已落库的提交回执。"""
        packet_id = payload.get("packet_id")
        if not isinstance(packet_id, str) or not re.fullmatch(r"[0-9a-f]{32}", packet_id):
            raise ValueError("工作包编号无效")
        path = self._run_dir(task_id) / "inputs" / f"{packet_id}.json"
        pending = read_json(path)
        if pending is not None:
            # 仅在重试时回查。未成功提交时允许针对同一包修正载荷。
            receipt = self._submission_receipt(task_id, packet_id)
            if receipt is not None:
                if pending != payload:
                    raise ResearchError("packet_already_submitted", "同一工作包已提交其他内容")
                return receipt
        atomic_json(path, payload)
        return self._call("submit", task_id, payload=payload)

    def _submission_receipt(self, task_id: str, packet_id: str) -> dict | None:
        """从已提交事务对应的事件恢复最小回执。"""
        for event in reversed(self._call("events", task_id)["events"]):
            if event["kind"].startswith("submitted_") and event["details"].get("packet_id") == packet_id:
                return {"contract_version": CONTRACT_VERSION, "registered": event["kind"].removeprefix("submitted_"),
                        "revision": event["revision"], "target": event["details"]["target"]}
        return None

    def _source_path(self, task_id: str, source: dict) -> Path:
        """定位任务材料根内的原件，防止过期定位和路径逃逸。"""
        materials = (self.store.run_dir(task_id) / "materials").resolve()
        path = (materials / source["relative_path"]).resolve()
        if not path.is_relative_to(materials) or not path.is_file():
            raise KeyError("当前任务的原始材料不存在")
        if _digest(path) != source["sha256"]:
            raise ResearchError("material_changed", "原材料已变化，需重新解析后回查")
        return path

    def source_path(self, task_id: str, source_id: str) -> Path:
        """由任务已登记的来源编号取得可下载的真实文件。"""
        with self.lock(task_id):
            for source in self.corpus(task_id)["sources"]:
                if source["source_id"] == source_id:
                    return self._source_path(task_id, source)
        raise KeyError("来源不存在")

    def evidence(self, task_id: str, identifier: str) -> dict:
        """返回原文块、来源元数据和 科研模块 提供的邻近证据。"""
        with self.lock(task_id):
            for source in self.corpus(task_id)["sources"]:
                for block in source["blocks"]:
                    if block["block_id"] == identifier:
                        self._source_path(task_id, source)
                        context = self.invoke("context", task_id, evidence=identifier)
                        return {"block": block, "source": {key: value for key, value in source.items()
                                                            if key not in {"relative_path", "blocks"}},
                                "context": context}
        raise KeyError("证据不存在")

    def _snapshot(self, task_id: str, status: dict) -> dict:
        """复用已登记修订的静态产物，实时任务信息由 detail 另行读取。"""
        revision = status["revision"]
        cached = self._snapshots.get(task_id)
        if cached is not None and cached[0] == revision:
            return cached[1]
        artifacts = {}
        for kind in ("corpus", "research", "report", "audits", "claims"):
            artifacts[kind] = self._call("artifact", task_id, kind=kind)["data"]
        artifacts["graph"] = self._call("graph", task_id)
        artifacts["navigation"] = self._call("navigate", task_id, limit=30)
        artifacts["history"] = [
            {"revision": event["revision"], "label": f"修订 {event['revision']}"}
            for event in self.invoke("events", task_id)["events"] if event["kind"] == "submitted_report"
        ]
        self._snapshots[task_id] = (revision, artifacts)
        return artifacts

    def detail(self, task_id: str) -> dict:
        """向工作台投影真实材料、稿件、审阅、进度和交付。"""
        with self.lock(task_id):
            task = self.store.get(task_id)
            status = self._call("status", task_id) if self.initialized(task_id) else {}
            data = self._snapshot(task_id, status) if status else {}
            corpus = data.get("corpus", {"sources": []})
            report, audits = data.get("report"), data.get("audits", {})
            topics = (data.get("research") or {}).get("plan", {}).get("questions", [])
            revision = status.get("revision")
            impact = status.get("impact", {})
            delivery = self._current_delivery(task_id, revision)
            checks = status.get("gate", {})
            progress = self._progress(corpus, topics, report, audits)
            return {
                "task": task, "corpus": corpus, "report": report, "topics": topics,
                "issues": status.get("problems", []), "audit": list(audits.values()),
                "events": self.store.events(task_id), "checks": checks, "history": data.get("history", []),
                "progress": progress, "draft_chapters": {}, "delivery": delivery,
                "claims": data.get("claims", []), "audits": audits, "research": data.get("research"),
                "graph": data.get("graph", {"nodes": [], "edges": []}), "navigation": data.get("navigation", {}),
                "status": status, "workflow": status, "revision": revision, "impact": impact,
            }

    @staticmethod
    def _progress(corpus: dict, topics: list, report: dict | None, audits: dict) -> dict:
        """按已登记对象和仍有效的审阅计算工作台阶段计数。"""
        chapters = (report or {}).get("chapters", [])
        counts = {"paragraph_reviews": ("forward", sum(len(chapter["paragraphs"]) for chapter in chapters)),
                  "omission_reviews": ("reverse", len(chapters))}
        progress = {}
        for key, (kind, count) in counts.items():
            completed = sum(record["kind"] == kind and record["status"] == "current" for record in audits.values())
            progress[key] = {"completed": completed, "pending": max(0, count - completed)}
        if topics:
            progress.update(requirements={"completed": 1}, sources={"completed": len(corpus["sources"])},
                            questions={"completed": len(topics)})
        return progress

    def history(self, task_id: str, revision: int) -> dict:
        """从 科研模块 正式提交事件取回指定正文版本。"""
        with self.lock(task_id):
            for event in self._call("events", task_id, after=revision - 1)["events"]:
                if event["revision"] == revision and event["kind"] == "submitted_report":
                    return event["details"]["registered"]["report"]
        raise KeyError("正文版本不存在")

    def _delivery_file(self, task_id: str, revision: int, review: bool) -> Path:
        """按正式修订保存审阅稿和交付候选，防止覆盖历史稿。"""
        if type(revision) is not int or revision < 1:
            raise ValueError("交付版本无效")
        name = "review.docx" if review else "report.docx"
        return self._run_dir(task_id) / "delivery" / str(revision) / name

    def _current_delivery(self, task_id: str, revision: int | None) -> dict:
        """只有交付修订仍有效且文件字节一致时才公开交付状态。"""
        delivery = read_json(self._run_dir(task_id) / "delivery.json", {})
        if not delivery or delivery.get("revision") != revision:
            return {}
        path = self._delivery_file(task_id, revision, delivery["delivery_kind"] == "review")
        if not path.is_file() or _digest(path) != delivery["docx_sha256"]:
            return {}
        # 旧任务的 final_candidate 同样可以按内容交付，版面验收单独保留。
        accepted = (delivery.get("delivery_kind") != "review"
                    and delivery.get("content_gate", {}).get("content_passed", False)
                    and delivery.get("readback", {}).get("passed", False))
        delivery = {**delivery, "content_accepted": accepted, "delivered": accepted,
                    "layout_status": delivery.get("layout_status", "verified" if delivery.get("layout_verified") else "not_rendered")}
        if delivery.get("layout_verified"):
            layout = read_json(path.with_suffix(".layout.json"), {})
            pdf = path.with_suffix(".pdf")
            if (layout.get("docx_sha256") != delivery["docx_sha256"] or not pdf.is_file()
                    or _digest(pdf) != layout.get("pdf_sha256")):
                return {**delivery, "layout_verified": False, "final_acceptance": False, "layout_status": "not_rendered"}
        return delivery

    def publish(self, task_id: str, review: bool = False) -> dict:
        """通过内容门控和真实 Word 回读后发布带修订的下载凭据。"""
        with self.lock(task_id):
            revision = self._call("status", task_id)["revision"]
            path = self._delivery_file(task_id, revision, review)
            if not review:
                gate = self._call("check", task_id)
                if not gate["content_passed"] or any(item["code"] == "serial_review" for item in gate["warnings"]):
                    raise ResearchError("delivery_gate_failed", "当前内容或独立审阅未通过交付门控，可导出审阅稿")
            current = self._current_delivery(task_id, revision)
            if current and (current["delivery_kind"] == "review") == review:
                return current
            result = self._call("export", task_id, output=path, review=review)
            if result["revision"] != revision or not result["readback"]["passed"] or _digest(path) != result["docx_sha256"]:
                raise ResearchError("delivery_mismatch", "Word 文件与当前修订不一致，请重新导出")
            accepted = not review and result["content_gate"]["content_passed"] and result["readback"]["passed"]
            result = {**result, "word_readback": result["readback"], "layout_verified": False,
                      "content_accepted": accepted, "delivered": accepted, "layout_status": "not_rendered"}
            atomic_json(self._run_dir(task_id) / "delivery.json", result)
            return result

    def delivery_path(self, task_id: str) -> Path:
        """下载时复核当前修订、Word 摘要以及候选稿的内容状态。"""
        with self.lock(task_id):
            revision = self._call("status", task_id)["revision"]
            delivery = self._current_delivery(task_id, revision)
            if not delivery:
                raise KeyError("当前版本尚无有效 Word，请先导出")
            if delivery["delivery_kind"] != "review" and not self._call("check", task_id)["content_passed"]:
                raise ResearchError("delivery_gate_failed", "交付门控状态已变化，请重新导出")
            return self._delivery_file(task_id, revision, delivery["delivery_kind"] == "review")

    def _layout(self, task_id: str, revision: int) -> tuple[Path, Path, dict]:
        """检查当前交付与目标修订一致并定位对应布局记录。"""
        docx = self.delivery_path(task_id)
        current = self._current_delivery(task_id, revision)
        if not current:
            raise ResearchError("delivery_revision_changed", "当前交付已变化，请刷新后核验")
        path = docx.with_suffix(".layout.json")
        return docx, path, read_json(path, {})

    def render_delivery(self, task_id: str, revision: int) -> dict:
        """真实渲染当前 Word 至 PDF，保留页数和字节摘要供人工检查。"""
        with self.lock(task_id):
            docx, layout_path, layout = self._layout(task_id, revision)
            pdf = docx.with_suffix(".pdf")
            if (layout and layout["docx_sha256"] == _digest(docx)
                    and pdf.is_file() and _digest(pdf) == layout["pdf_sha256"]):
                # 旧任务可能已有有效预览，但交付旁车尚无新工作台使用的版面字段。
                current = self._current_delivery(task_id, revision)
                atomic_json(self._run_dir(task_id) / "delivery.json", {
                    **current, "layout": layout,
                    "layout_status": "verified" if current.get("layout_verified") else "rendered",
                })
                return layout
            engine = "word" if sys.platform == "win32" else "libreoffice"
            if shutil.which("soffice") or shutil.which("libreoffice"):
                engine = "libreoffice"
            # 临时目录避免进程中止时将半成品 PDF 暴露为待检版面。
            with tempfile.TemporaryDirectory(dir=docx.parent) as staging:
                preview = Path(staging) / pdf.name
                rendered = self._call("render", task_id, docx=docx, pdf=preview, engine=engine)
                os.replace(preview, pdf)
                atomic_json(layout_path, rendered)
            current = self._current_delivery(task_id, revision)
            atomic_json(self._run_dir(task_id) / "delivery.json", {
                **current, "layout_status": "rendered", "layout": rendered,
                "layout_verified": False, "final_acceptance": False,
            })
            return rendered

    def layout_path(self, task_id: str, revision: int) -> Path:
        """预览端点只返回与当前稿件摘要匹配的真实 PDF。"""
        with self.lock(task_id):
            docx, _, layout = self._layout(task_id, revision)
            pdf = docx.with_suffix(".pdf")
            if not layout or layout["docx_sha256"] != _digest(docx) or not pdf.is_file() or _digest(pdf) != layout["pdf_sha256"]:
                raise KeyError("当前版本尚无有效版面预览")
            return pdf

    def verify_delivery(self, task_id: str, revision: int, inspected_pages: list[int], reviewer: str = "用户",
                        *, pdf_sha256: str | None = None) -> dict:
        """记录用户确认的页次，由原生模块复核当前 Word、PDF 和版面。"""
        with self.lock(task_id):
            docx, layout_path, layout = self._layout(task_id, revision)
            self.layout_path(task_id, revision)
            if pdf_sha256 is not None and pdf_sha256 != layout["pdf_sha256"]:
                raise ResearchError("delivery_preview_changed", "版面文件已变化，请重新打开并检查")
            if (not isinstance(inspected_pages, list) or any(type(page) is not int for page in inspected_pages)
                    or sorted(inspected_pages) != list(range(1, layout["pages"] + 1)) or not reviewer.strip()):
                raise ValueError("请确认已检查当前 PDF 的全部页面")
            layout = {**layout, "inspected_pages": sorted(inspected_pages), "reviewer": reviewer.strip()}
            atomic_json(layout_path, layout)
            result = self._call("verify", task_id, docx=docx, layout=layout_path)
            current = self._current_delivery(task_id, revision)
            if not current or result["revision"] != revision:
                raise ResearchError("delivery_revision_changed", "当前交付已变化，请刷新后核验")
            updated = {**current, **result, "word_readback": result["readback"],
                       "layout_status": "verified" if result["layout_verified"] else "rendered", "layout": layout,
                       "final_acceptance": result["final_acceptance"] and current["delivery_kind"] != "review"}
            atomic_json(self._run_dir(task_id) / "delivery.json", updated)
            return updated
