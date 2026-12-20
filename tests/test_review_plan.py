"""离线核对正审的补查轮次、证据归属及来源变更后的复审范围。"""

import tempfile
import unittest
from unittest.mock import Mock

from docx import Document
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import PrivateAttr

from app.backend.agent.research import ResearchRunner
from app.backend.research import ResearchService
from app.backend.research.contracts import schema
from app.backend.research.review_plan import review_plan
from app.backend.storage import Store


class ReviewProbe(BaseChatModel):
    """记录 SDK 每轮真正绑定的工具，故意请求越权或超轮次的读取。"""

    actions: list[str]
    _bound: list = PrivateAttr(default_factory=list)

    @property
    def _llm_type(self):
        """使用本地固定回复，避免访问任何模型服务。"""
        return "offline-review-probe"

    def bind_tools(self, tools, **kwargs):
        """同时接受 SDK 函数描述与工具对象。"""
        self._bound.append({t.name if hasattr(t, "name") else t.get("name") or t["function"]["name"] for t in tools})
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        """依次尝试取证，最后提交结构化结果，测试不依赖网络和模型随机性。"""
        index = len(self._bound) - 1
        name = self.actions[index] if index < len(self.actions) else "YanxuWorkResult"
        args = {"read_evidence": {"evidence": "extra"}, "search_materials": {"query": "候车时间"},
                "YanxuWorkResult": {"reason": "测试工具边界", "claims": []}}[name]
        response = AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call-{index}"}])
        return ChatResult(generations=[ChatGeneration(message=response)])


class ReviewToolTests(unittest.IsolatedAsyncioTestCase):
    """按真实策略建图，同时验证工具目录与执行边界。"""

    async def test_review_modes_limit_tools_and_execution(self):
        """直接审阅禁止补查，对照可检索一轮，缺失论断可补读两轮，越界均不可执行。"""
        read, search = "read_evidence", "search_materials"
        result_only = {"YanxuWorkResult"}
        basic = result_only | {search, "evidence_context"}
        cases = [
            ("室内测量。", "direct", [read], result_only, []),
            ("耗时为8秒。", "compare", [read], basic | {"check_quantity"}, []),
            ("耗时为8秒。", "compare", [search, search], basic | {"check_quantity"}, ["search"]),
            ("材料未提供夜间样本。", "investigate", [read, search, read],
             basic | {read, "navigate_materials"}, ["read", "search"]),
        ]
        for text, mode, actions, allowed, expected in cases:
            with self.subTest(mode=mode, actions=actions):
                evidence = [{"evidence_id": "e", "source_id": "s", "text": text, "total_chars": len(text)}]
                plan = review_plan({"text": text, "citations": [{"evidence_ids": ["e"]}]}, evidence)
                self.assertEqual(plan["mode"], mode)
                bridge = Mock()
                bridge.read.return_value = {"text": "样本", "location": "附表", "offset": 0, "next_offset": None,
                                            "total_chars": 2}
                bridge.search.return_value = {"items": []}
                runner = ResearchRunner(None, bridge)
                runner.definitions = schema()["$defs"]
                tools = runner.packet_tools("task", {"kind": "forward", "packet_id": "packet",
                                                     "data": {"evidence": evidence}}, Mock())
                model = ReviewProbe(actions=actions)
                agent = runner.build_agent(model, tools, "forward", review=plan)
                output = await agent.ainvoke({"messages": [HumanMessage(content=text)]}, {"recursion_limit": 30})
                self.assertIn("structured_response", output)
                turns = plan["lookup_turns"]
                self.assertEqual(model._bound, [allowed] * turns + [result_only] * (len(actions) + 1 - turns))
                self.assertEqual([call[0] for call in bridge.method_calls], expected)
                self.assertTrue(any(isinstance(m, ToolMessage) and m.status == "error" for m in output["messages"]))

    def test_missing_and_partial_evidence_override_simple_claim(self):
        """原文缺块、截断或无引文必须扩展；相同来源的多个块不等于多源。"""
        p = {"text": "室内测量。", "citations": [{"evidence_ids": ["a", "b"]}]}
        a, b = [{"evidence_id": key, "source_id": "s", "text": "测量", "total_chars": 2} for key in ("a", "b")]
        self.assertEqual(review_plan(p, [a, b])["mode"], "direct")
        self.assertEqual(review_plan(p, [a, dict(b, source_id="other")])["mode"], "compare")
        for paragraph, evidence in [(p, [a]), (p, [a, dict(b, total_chars=3)]), (dict(p, citations=[]), [])]:
            plan = review_plan(paragraph, evidence)
            self.assertEqual((plan["mode"], plan["lookup_turns"]), ("investigate", 3))
            self.assertIn("incomplete", plan["signals"])


class ReviewDependencyTests(unittest.TestCase):
    """用临时 Word 和 SQLite 走实际解析、工作包签发、登记、回读与增量复审。"""

    @staticmethod
    def write_docx(path, *paragraphs):
        """按段落写入本例专用材料。"""
        doc = Document()
        for text in paragraphs:
            doc.add_paragraph(text)
        doc.save(path)

    def reviewed_task(self, with_candidate):
        """构造同一来源的两段引文，只有第二段需要检索其他来源。"""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = Store(directory.name)
        task = store.create("候车测量", "检查样本覆盖情况。", 1)["id"]
        folder = store.run_dir(task) / "materials"
        self.write_docx(folder / "初报.docx", "记录由站务员填写。", "枢纽候车初报仅提供早高峰样本。")
        extra = folder / "复核.docx"
        if with_candidate:
            self.write_docx(extra, "枢纽候车初报的早高峰样本由三名职员复核。")
        service = ResearchService(store)
        service.ingest(task)
        sources = {s["name"]: s for s in service.corpus(task)["sources"]}
        source = sources["初报.docx"]

        def submit(kind, result, pid=None):
            """通过签发的工作包提交，避免直接写入审阅状态。"""
            packet = service.packet(task, kind, pid)
            payload = {"contract_version": "1.0", "packet_id": packet["packet_id"], "result": result}
            {"research": service.save_research, "report": service.save_report,
             "forward": service.submit_audit}[kind](task, payload)

        findings, paragraphs, reviews = [], [], {}
        for i, block in enumerate(source["blocks"], 1):
            text, eid, fid, pid = block["text"], block["block_id"], f"f{i}", f"p{i}"
            span = {"start": 0, "end": len(text), "quote": text}
            refs = [{**span, "evidence_id": eid, "relation": "supports", "attribution": ""}]
            findings.append({"id": fid, "question_id": "q", "statement": text, "conditions": "限初报", "evidence": refs})
            paragraphs.append({"paragraph_id": pid, "text": text, "role": "body", "finding_ids": [fid],
                               "citations": [{"text": text, "start": 0, "evidence_ids": [eid]}]})
            reviews[pid] = {"executor": {"mode": "isolated", "engine": "fixture", "context_id": "review-" + pid,
                                         "writer_context_id": "writer"}, "reason": "初报逐字核对", "claims": [
                {**span, "kind": "fact", "statement": text, "reason": "初报有记载", "verdict": "supported",
                 "limitations_in_text": False, "evidence": refs, "finding_ids": [fid], "numeric": []}]}
        submit("research", {"plan": {"question": "初报记录了什么？", "questions": [
            {"id": "q", "question": "抽样范围？", "source_ids": [source["source_id"]], "chapter_id": "ch"}]},
            "findings": findings})
        submit("report", {"report": {"title": "候车测量", "chapters": [
            {"chapter_id": "ch", "title": "样本", "paragraphs": paragraphs}]}, "writer_context": "writer"})
        for pid, result in reviews.items():
            submit("forward", result, pid)
        return ResearchService(store), task, extra

    def test_candidate_changes_stale_only_the_searching_audit(self):
        """候选形成复审依赖，但不自动成为正文引文或事实的支持证据。"""
        service, task, extra = self.reviewed_task(with_candidate=True)
        detail = service.detail(task)
        sources = {s["name"]: s for s in detail["corpus"]["sources"]}
        candidate = sources["复核.docx"]["blocks"][0]["block_id"]
        cited = sources["初报.docx"]["blocks"][1]["block_id"]
        direct, audit = [detail["audits"]["forward:" + pid] for pid in ("p1", "p2")]
        self.assertEqual(direct["comparison_ids"], [])
        self.assertEqual(audit["review_plan"]["mode"], "investigate")
        self.assertEqual(audit["comparison_ids"], [candidate])
        self.assertIn(candidate, audit["evidence_ids"])
        self.assertEqual([ref["evidence_id"] for ref in audit["claims"][0]["evidence"]], [cited])
        edges = detail["graph"]["edges"]
        self.assertIn({"source": "audit:forward:p2", "kind": "depends_on", "target": candidate}, edges)
        self.assertIn({"source": cited, "kind": "supports", "target": audit["claims"][0]["claim_id"]}, edges)
        self.assertFalse(any((e["source"] == candidate and e["kind"] in {"supports", "contradicts"})
                             or (e["target"] == candidate and e["kind"] == "references") for e in edges))
        self.write_docx(extra, "枢纽候车初报的早高峰样本由四名职员复核。")
        impact = service.update_sources(task)["impact"]
        self.assertEqual(impact["stale_audits"], ["forward:p2"])
        self.assertEqual(impact["reused_audits"], ["forward:p1"])

    def test_empty_search_still_tracks_new_sources(self):
        """查无旁证也要记录检索范围，新增反例时不能复用旧的缺失判断。"""
        service, task, extra = self.reviewed_task(with_candidate=False)
        audit = service.artifact(task, "audits")["data"]["forward:p2"]
        self.assertEqual(audit["comparison_ids"], [])
        self.assertTrue(any(s["source_id"] is None and "早高峰" in s["query"] for s in audit["scopes"]))
        self.write_docx(extra, "枢纽候车初报附录还提供夜间样本。")
        impact = service.update_sources(task)["impact"]
        self.assertEqual(impact["stale_audits"], ["forward:p2"])
        self.assertEqual(impact["reused_audits"], ["forward:p1"])
