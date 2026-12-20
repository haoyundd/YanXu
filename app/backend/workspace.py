"""研序的任务读模型。列表、正文、图谱、核查明细和原件按需返回，旧任务从不进入队列。"""
from __future__ import annotations

from collections import Counter, OrderedDict
from dataclasses import dataclass
from functools import cached_property
import json
from pathlib import Path
import re
import sqlite3
import threading

from .archives import Catalog, Entry, read_database
from .research.evidence import resolve_context
from .research.materials import indexes
from .research.research_workflow import build_graph, gate, paragraph_map
from .research.run_store import RunStore
from .research.service import ResearchService, _digest
from .research.source_requirements import chapter_citation_gaps, chapter_source_rules
from .storage import read_json


def select_fields(record, *keys):
    """只投影界面实际使用的字段，避免重复嵌套原文、核验过程及内部路径。"""
    return {k: record[k] for k in keys if k in record}


def file_stamp(path):
    """用文件元信息判断是否需要重新提取快照，不作为交付文件的验收依据。"""
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size
    except FileNotFoundError:
        return None


def _legacy_data(entry):
    """旧版只读取本地 JSON 的既有正文及材料，绝不执行旧 Skill 或将其判断解释为新版审阅。"""
    corpus = read_json(entry.folder / "corpus.json", {"sources": []})
    ledger = read_json(entry.folder / "review_v4.json", {})
    for source in corpus["sources"]:
        source["relative_path"] = source["name"]
        source.pop("path", None)
    return ledger.get("content_revision", 0), {
        "report": ledger.get("report") or None, "corpus": corpus, "research": None,
        "audits": {}, "task": {}, "last_impact": {},
        "legacy_reviews": [{"target": k, **select_fields(v, "status", "reason", "summary")}
                           for k, v in ledger.get("paragraph_reviews", {}).items()],
        "legacy_hashes": select_fields(ledger, "content_hash", "citation_hash"),
    }, []


def _load(entry, requested):
    """按 submitted_report 确认正文身份，状态号、正文变更次数都不能代替它。"""
    if entry.legacy:
        if requested is not None:
            raise KeyError("旧版没有可核对的正文版本")
        return _legacy_data(entry)
    path = entry.folder / "v5/run.sqlite3"
    if not path.is_file():
        if requested is not None:
            raise KeyError("当前没有已登记的报告")
        return 0, {"corpus": {"sources": []}, "report": None, "research": None,
                   "audits": {}, "task": {}, "last_impact": {}}, []
    if path.resolve() != path:
        raise ValueError("科研运行路径已变化")
    with read_database(path, archived=entry.readonly) as db:
        revision, state = RunStore.load(db)
        history = [{"revision": rev, "time": date, "label": "初稿" if not i else f"第 {i + 1} 版"}
                   for i, (rev, date) in enumerate(db.execute(
                       "SELECT revision,time FROM events WHERE kind='submitted_report' ORDER BY sequence"))]
        if requested is not None:
            numbers = [row["revision"] for row in history]
            if requested not in numbers:
                raise KeyError("这个编号不对应已登记正文")
            if requested != numbers[-1]:
                # 历史仅重放该版之后、下一次提交之前的裁决，缺失时保持未知。
                end = numbers[numbers.index(requested) + 1]
                state.update(audits={}, last_impact={}, research=None, report=None)
                for kind, raw in db.execute("SELECT kind,body FROM events WHERE revision>=? AND revision<? "
                                             "ORDER BY sequence", (requested, end)):
                    record = json.loads(raw).get("registered") or {}
                    if kind == "submitted_report":
                        state["report"] = record.get("report")
                    elif kind in {"submitted_forward", "submitted_reverse", "submitted_global"}:
                        if record.get("target") and record.get("kind"):
                            state["audits"][f'{record["kind"]}:{record["target"]}'] = record
                    elif kind not in {"revision_authorized"}:
                        state["audits"].clear()
                if not state["report"]:
                    raise KeyError("该版本缺少正文记录")
                # 材料更换后旧证据块即使同名，也不可将现有文本当作当时的原文。
                if db.execute("SELECT 1 FROM events WHERE revision>? AND kind LIKE '%source%' LIMIT 1",
                              (requested,)).fetchone():
                    state["past_materials_unavailable"] = True
                    state["corpus"] = {"sources": []}
    return revision, state, history


@dataclass
class Snapshot:
    """一次查询引用同一份只读数据。版本改变时整体替换，聊天和图谱均不改动底层对象。"""

    entry: Entry
    revision: int
    state: dict
    history: list
    report_revision: int | None
    historical: bool

    @property
    def report(self):
        return self.state.get("report")

    @property
    def corpus(self):
        return self.state["corpus"]

    @cached_property
    def _index(self):
        return indexes(self.corpus)

    @property
    def sources(self):
        return self._index[0]

    @property
    def blocks(self):
        return self._index[1]

    @cached_property
    def paragraphs(self):
        return paragraph_map(self.report)

    @cached_property
    def audits(self):
        return list(self.state["audits"].values())

    @cached_property
    def claims(self):
        return {claim["claim_id"]: (audit["target"], claim) for audit in self.audits
                if audit.get("status") == "current" for claim in audit.get("claims", [])}

    @cached_property
    def source_coverage(self):
        """从正文引文计算实际使用数。事后补查单列，绝不追溯修改历史门控。"""
        chapters = (self.report or {}).get("chapters", [])
        names = {key: block["source_name"] for key, block in self.blocks.items() if block["role"] == "reference"}
        cited = {names[eid] for _, p in self.paragraphs.values() for cite in p.get("citations", [])
                 for eid in cite.get("evidence_ids", []) if eid in names}
        rules = self.state.get("chapter_requirements") or chapter_source_rules(self.corpus, chapters)
        missing = [gap for ch in chapters for gap in chapter_citation_gaps(ch, rules, names)] if rules else []
        return {"files": len(self.sources), "references": sum(s["role"] == "reference" for s in self.sources.values()),
                "cited": sorted(cited), "missing": missing, "rules": rules,
                "retrospective": "chapter_requirements" not in self.state or self.historical}

    @cached_property
    def delivery(self):
        """展示前核实交付版本和摘要。旧版仅支持有完整回读凭证的 Word。"""
        if self.historical:
            return {}
        if not self.entry.legacy:
            return ResearchService(self.entry.store)._current_delivery(self.entry.task_id, self.revision)
        record = read_json(self.entry.folder / "delivery.json", {})
        file = self.entry.folder / "report.docx"
        proof = record.get("word_readback", {})
        if (proof.get("passed") and file.is_file() and file.resolve() == file
                and _digest(file) == proof.get("docx_sha256")
                and all(record.get(k) == v for k, v in self.state["legacy_hashes"].items())):
            return record
        return {}

    @cached_property
    def checks(self):
        """历史任务优先使用当时的交付检查回执，不能用新规则重算并冒充当时结论。"""
        if self.historical or self.entry.legacy or not self.revision:
            return {"errors": [], "record_missing": True}
        if self.entry.readonly:
            return self.delivery.get("content_gate") or {"errors": [], "record_missing": True}
        return gate(self.state)

    @cached_property
    def problems(self):
        return [p for p in self.checks["errors"] if p["code"] not in ("work_pending", "missing_report")]

    @cached_property
    def graph(self):
        """仅在打开图谱时构造。去掉与报告及审阅详情重复的嵌套数据，保留真实边。"""
        if self.entry.legacy or self.historical or not self.revision:
            return {"nodes": [], "edges": []}
        graph = build_graph(self.state)
        keys = ("name", "source_id", "role", "location", "preview", "statement", "chapter_id", "paragraph_id",
                "verdict", "target", "status", "kind", "text", "quote", "reason", "claim_id")
        nodes = []
        for n in graph["nodes"]:
            data = select_fields(n["data"], *keys)
            if n["kind"] == "Claim" and n["id"] not in self.claims:
                data["status"] = "stale"
            nodes.append({"id": n["id"], "kind": n["kind"], "data": data})
        return {"nodes": nodes, "edges": graph["edges"]}

    def source_path(self, source_id):
        """下载、回查及聊天引文共用原件归属与摘要验证。"""
        source = self.sources[source_id]
        materials = self.entry.folder / "materials"
        if materials.resolve() != materials:
            raise ValueError("材料目录已变化")
        return ResearchService(self.entry.store)._source_path(self.entry.task_id, source)

    def evidence(self, eid):
        """原文以实际块为单位提供，表格附带列头、单位与同表邻文。"""
        block = self.blocks[eid]
        source = self.sources[block["source_id"]]
        self.source_path(source["source_id"])
        context = {}
        if source["role"] == "reference":
            context = select_fields(resolve_context(self.corpus, eid), "context_blocks", "unit_blocks", "boundary")
        return {"source": select_fields(source, "source_id", "name", "role", "sha256"),
                "block": block, "context": context}

    def public(self):
        """返回首屏所需的科研概览和引文目录，正文、审计明细、证据全文、图谱分别请求。"""
        task = self.entry.store.get(self.entry.task_id)
        research = self.state.get("research") or {}
        plan = research.get("plan") or {}
        topics = plan.get("questions", [])
        progress = ResearchService._progress(self.corpus, topics, self.report, self.state["audits"])
        sources = [{**select_fields(s, "source_id", "name", "role", "parse_status", "limitations"),
                    "count": len(s["blocks"])}
                   for s in self.sources.values()]
        problems = self.problems
        reports = (self.report or {}).get("chapters", [])
        counts = Counter(p["code"] for p in problems)
        impact = self.state.get("last_impact") or {}
        last = self.entry.store.events(self.entry.task_id, limit=1)
        return {
            "task": {**self.entry.present(task), **select_fields(task, "instructions"),
                     "run_settings": select_fields(task.get("run_settings") or {}, "model", "max_calls",
                                                   "max_tokens", "max_seconds", "max_revisions")},
            "last_event": last[0] if last else None,
            "history": self.history, "revision": self.revision, "report_revision": self.report_revision,
            "historical": self.historical, "legacy_reviews": self.state.get("legacy_reviews", []),
            "past_materials_unavailable": bool(self.state.get("past_materials_unavailable")),
            "corpus": {"sources": sources}, "coverage": self.source_coverage,
            "topics": topics, "research": {"plan": plan, "findings": [
                {**select_fields(f, "id", "question_id", "statement", "conditions"),
                 "evidence": [select_fields(ref, "evidence_id", "relation") for ref in f["evidence"]]}
                for f in research.get("findings", [])]},
            "progress": progress, "checks": select_fields(self.checks, "content_passed", "record_missing", "warnings"),
            "impact": {**select_fields(impact, "strategy", "direct", "indirect", "reused_audits", "stale_audits"),
                       "reusable_count": len(impact.get("reusable", []))},
            "delivery": {**select_fields(self.delivery, "delivery_kind", "word_readback", "readback", "revision", "delivered",
                                        "layout_verified", "layout_status", "content_accepted", "final_acceptance"),
                         **({"layout": select_fields(self.delivery["layout"], "pdf_sha256", "pages", "engine")}
                            if self.delivery.get("layout") else {})},
            "summary": {"counts": counts, "problems": len(problems), "paragraphs": len(self.paragraphs),
                        "revisions": self.state.get("report_revisions", 0) if not self.historical else None,
                        "findings": len(research.get("findings", [])),
                        "unresolved_locations": len({p["target"] for p in problems if p.get("target") in self.paragraphs}),
                        "contradictions": sum(c.get("verdict") == "contradicted" for _, c in self.claims.values()),
                        "verification_format": sum(p.get("detail", {}).get("code") in {
                            "input_count", "invalid_spec", "invalid_span", "numeric_binding_missing", "partial_quantity"
                        } for p in problems if p["code"] == "numeric_fail"),
                        "chapters": [{"chapter_id": ch["chapter_id"], "title": ch["title"]} for ch in reports],
                        "characters": sum(len(re.findall(r"[\u3400-\u9fff]", p["text"])) for _, p
                                          in self.paragraphs.values() if p.get("role") == "body"),
                        "audit_count": len(self.audits), "global_review": any(a["kind"] == "global"
                         and a["status"] == "current" for a in self.audits)},
        }


class Workspace:
    """将磁盘修订投影为不可变的按需视图，限制同时驻留的长文任务数量。"""

    def __init__(self, catalog: Catalog, bridge: ResearchService):
        self.catalog, self.bridge = catalog, bridge
        self._cache = OrderedDict()
        self._guard = threading.Lock()

    def with_review_handoff(self, task: dict, view: Snapshot | None = None) -> dict:
        """本机交付的审阅副本只增加文件交付标记，不改档案运行状态、内容验收或正式交付凭据。"""
        if task["origin"] != "archive" or task["status"] != "review" or (view and view.historical):
            return task
        tid = task["id"]
        folder = self.catalog.store.root / "review-deliveries" / tid
        if not folder.is_dir():
            return task
        try:
            snap = view or self.snapshot(tid)
            copy = folder / f"审阅稿-{snap.revision}.docx"
            if not copy.is_file() or copy.resolve() != copy:
                return task
            # 缓存中的回执可能早于原件变动，每次查询都核对源文件、Word 回读和交付副本。
            proof = ResearchService(snap.entry.store)._current_delivery(tid, snap.revision)
            readback = proof.get("word_readback") or proof.get("readback") or {}
            if (proof.get("delivery_kind") == "review" and readback.get("passed") is True
                    and readback.get("docx_sha256") == proof.get("docx_sha256") == _digest(copy)):
                return {**task, "review_delivered": True}
        except (KeyError, OSError, ValueError, sqlite3.DatabaseError):
            # 副本不可访问时，原有任务和其他历史档案仍应可浏览。
            pass
        return task

    def snapshot(self, tid: str, version: int | None = None, *, fresh=False) -> Snapshot:
        """以受信任的目录和版本作为缓存键。下载、提交时强制重读以核实当前修订。"""
        entry = self.catalog.entry(tid)
        folder = entry.folder
        paths = ([folder / "review_v4.json", folder / "delivery.json", folder / "report.docx"] if entry.legacy else
                 [folder / "v5" / f for f in ("run.sqlite3", "run.sqlite3-wal", "delivery.json")])
        with self.bridge.lock(tid):
            key = (folder, version, *(file_stamp(path) for path in paths))
            with self._guard:
                if not fresh and key in self._cache:
                    self._cache.move_to_end(key)
                    return self._cache[key]
            try:
                revision, state, history = _load(entry, version)
            except sqlite3.DatabaseError:
                raise ValueError("原任务记录不可读取，请核对档案是否完整") from None
            current = history[-1]["revision"] if history else None
            snapshot = Snapshot(entry, revision, state, history, version if version is not None else current,
                                version is not None and version != current)
            with self._guard:
                self._cache[key] = snapshot
                while len(self._cache) > 6:
                    self._cache.popitem(last=False)
            return snapshot
