"""经 FastAPI、Deep Agents、原生科研模块和 SQLite 验证科研链路。"""

import json
import copy
import asyncio
import sys
import tempfile
import time
import unittest
from typing import Any
from types import SimpleNamespace
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from docx import Document
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pypdfium2 import PdfDocument

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from app.backend.main import create_app
from auth_support import signed_in
from app.backend.agent.research import ResearchRunner, AnchorError
from app.backend.skill_v5 import _digest
from app.backend.storage import atomic_json

REPORT_TEXT = "这份记录所讨论的测量仅在室内进行，等待时间为3秒。材料可以说明实验环境，但没有提供跨多个环境的观察结果。该条说明限于当前记录所覆盖的范围。本文据此保留实验条件，单独记录场地信息，并在概括方法时采用原件给定的条件作为解释依据。进一步的比较需要其他研究设计与原件。"
SOURCE_TEXT = "采用室内测量，等待时间为3秒。"
FIRST_SENTENCE = REPORT_TEXT.index("。") + 1


class ScriptedResearchModel(BaseChatModel):
    """按收到的真实 v5 工作包返回固定业务结果，模型调用仍由 SDK 执行。"""

    evidence_id: str
    source_id: str

    @property
    def _llm_type(self):
        """为框架事件标明离线模型。"""
        return "test-research-packets"

    def bind_tools(self, tools, **kwargs):
        """接收 SDK 注册的动态工具，测试不进行网络请求。"""
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        """为研究、写作和每类独立审阅生成合同字段。"""
        user_text = next(item.content for item in messages if isinstance(item, HumanMessage))
        try:
            data = json.loads(user_text)
        except json.JSONDecodeError:
            # 框架只把主 Agent 的委派说明带入新专家会话。
            specialist = AIMessage(content="已复核室内测量记录，可由主 Agent 按工作包原文登记。",
                                   usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120})
            return ChatResult(generations=[ChatGeneration(message=specialist)])
        kind = data["kind"]
        anchor = {"evidence_id": self.evidence_id, "passage_id": f"span:0:{len(SOURCE_TEXT)}",
                  "relation": "supports", "attribution": ""}
        tool_name = "YanxuWorkResult"
        if kind == "research" and not any(isinstance(item, ToolMessage) for item in messages):
            tool_name, result = "task", {"subagent_type": "research-expert", "description": "独立辨析测量条件。"}
        elif kind == "research":
            result = {"plan": {"question": "研究记录覆盖什么环境？", "questions": [
                {"id": "q1", "question": "测量环境在哪里？", "source_ids": [self.source_id], "chapter_id": "ch1"},
            ]}, "findings": [{"id": "f1", "question_id": "q1", "statement": SOURCE_TEXT,
                              "conditions": "仅限该记录", "evidence": [anchor]}]}
        elif kind == "report" and not data.get("validation_feedback"):
            # 注入被供应商返回的非法结构化工具参数，应用应开启有限修复轮次。
            invalid = AIMessage(content="", invalid_tool_calls=[
                {"name": "YanxuWorkResult", "args": "{\"report\":", "id": "malformed-report",
                 "error": "Invalid JSON"},
            ], usage_metadata={"input_tokens": 1000, "output_tokens": 10, "total_tokens": 1010})
            return ChatResult(generations=[ChatGeneration(message=invalid)])
        elif kind == "report":
            result = {"report": {"title": "测量记录", "chapters": [{"chapter_id": "ch1", "title": "测量条件",
                       "paragraphs": [{"paragraph_id": "p1", "role": "body",
                                       "finding_ids": ["f1"], "segments": [
                                           {"text": REPORT_TEXT[:FIRST_SENTENCE], "evidence_ids": [self.evidence_id]},
                                           {"text": REPORT_TEXT[FIRST_SENTENCE:], "evidence_ids": []},
                                       ]}]}]}}
            if data["data"].get("current_report"):
                paragraph = result["report"]["chapters"][0]["paragraphs"][0]
                paragraph["segments"].append({"text": "本次补充仅强调材料覆盖范围。", "evidence_ids": []})
                result = {"updates": [{"chapter_id": "ch1", "paragraph": paragraph}]}
        elif kind == "forward":
            result = {"reason": "核对室内测量及适用边界", "claims": [
                {"kind": "fact", "start": 0, "end": FIRST_SENTENCE, "quote": REPORT_TEXT[:FIRST_SENTENCE],
                 "statement": SOURCE_TEXT,
                 "verdict": "supported", "reason": "记录说明采取室内测量", "limitations_in_text": True,
                 "evidence": [anchor], "finding_ids": ["f1"], "numeric": [{
                     "operation": "direct", "reported": {"literal": "3秒", "value": "3", "unit": "秒"},
                     "inputs": [{"evidence_id": self.evidence_id, "value": "3", "unit": "秒",
                                 "start": SOURCE_TEXT.index("3秒"), "end": SOURCE_TEXT.index("3秒") + 2}],
                 }]},
            ]}
        elif kind == "reverse" and not any(isinstance(item, ToolMessage) for item in messages):
            tool_name, result = "read_evidence", {"evidence": self.evidence_id}
        else:
            result = {"reason": "比对原件和对应研究范围，未见实质遗漏", "issues": []}
        response = AIMessage(content="", tool_calls=[{"name": tool_name, "args": result, "id": f"{kind}-{tool_name}"}],
                             usage_metadata={"input_tokens": 1000, "output_tokens": 50, "total_tokens": 1050})
        return ChatResult(generations=[ChatGeneration(message=response)])


class ResearchWebTests(unittest.TestCase):
    """通过真实 API 确认终验、预算停止和无可用资料两条失败边界。"""

    def upload(self, client: TestClient, text: str):
        """用实际 Word 文件经过上传校验和 Skill 解析。"""
        source = Document()
        if text:
            source.add_paragraph(text)
        stream = BytesIO()
        source.save(stream)
        return client.post("/api/tasks", data={"title": "测量记录", "instructions": "核对原始记录。", "min_chars": 100},
                           files={"files": ("source.docx", stream.getvalue(),
                                            "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})

    def settled(self, store, task_id: str):
        """等待 Worker 到达可查看结果的状态，避免固定等待造成误判。"""
        until = time.monotonic() + 90
        while time.monotonic() < until:
            task = store.get(task_id)
            if task["status"] not in {"queued", "running", "pausing", "cancelling"}:
                return task
            time.sleep(0.15)
        self.fail("Worker 未在 90 秒内返回")

    def test_missing_usage_stops_automatic_replay(self):
        """网络中断可能已产生费用，在无回执时保留预留量，等本人确认后再从检查点继续。"""
        calls = []

        class InterruptedModel(ScriptedResearchModel):
            """首个真实 SDK 请求在用量返回前中断，后续仅响应用户手动续跑。"""
            def _generate(self, messages, stop=None, run_manager=None, **kwargs):
                calls.append(len(messages))
                if len(calls) == 1:
                    raise TimeoutError("simulated")
                return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

        evidence = {}
        with tempfile.TemporaryDirectory() as root, TestClient(create_app(
            root, model_factory=lambda key, settings: InterruptedModel(**evidence),
        )) as client:
            signed_in(client)
            app = client.app
            tid = self.upload(client, SOURCE_TEXT).raise_for_status().json()["id"]
            source = app.state.bridge.corpus(tid)["sources"][0]
            evidence.update(evidence_id=source["blocks"][0]["block_id"], source_id=source["source_id"])
            client.post(f"/api/tasks/{tid}/start").raise_for_status()
            stopped = self.settled(app.state.store, tid)
            self.assertEqual(len(calls), 1, (stopped["status"], stopped.get("error_type")))
            self.assertEqual((stopped["status"], stopped["error_type"]), ("paused", "quota_unsettled"))
            quota = client.get("/api/auth/session").json()["quota"]
            self.assertEqual(quota["pending"], 1)
            self.assertGreater(quota["reserved"], 0)
            self.assertEqual(quota["reserved"], stopped["usage"]["reserved_tokens"])
            client.post(f"/api/tasks/{tid}/resume").raise_for_status()
            complete = self.settled(app.state.store, tid)
            self.assertEqual(complete["status"], "completed")
            self.assertEqual(complete["run_id"], stopped["run_id"])
            self.assertEqual(complete["usage"]["calls"], len(calls))
            final = client.get("/api/auth/session").json()["quota"]
            self.assertEqual((final["pending"], final["reserved"]), (1, quota["reserved"]))
            self.assertEqual(final["research"], complete["usage"]["tokens"])

    def test_checkpointed_sdk_audit_and_layout_confirmation(self):
        """从上传到独立审阅，再确认当前 PDF 版本并检查 Trace。"""
        with tempfile.TemporaryDirectory() as root:
            evidence = {}
            app = create_app(root, model_factory=lambda key, settings: ScriptedResearchModel(**evidence))
            bridge = app.state.bridge

            def render_fixture(task_id, revision):
                """生成单页离线 PDF 夹具，以单独验证人工确认和摘要绑定。"""
                word = bridge.delivery_path(task_id)
                pdf = word.with_suffix(".pdf")
                if pdf.is_file():
                    return json.loads(word.with_suffix(".layout.json").read_text(encoding="utf-8"))
                with PdfDocument.new() as document:
                    document.new_page(300, 400)
                    document.save(pdf)
                manifest = {"contract_version": "1.0", "docx_sha256": _digest(word), "pdf": pdf.name,
                            "pdf_sha256": _digest(pdf), "engine": "fixture", "pages": 1,
                            "inspected_pages": [], "reviewer": ""}
                atomic_json(word.with_suffix(".layout.json"), manifest)
                return manifest

            with patch.object(bridge, "render_delivery", side_effect=render_fixture), TestClient(app) as client:
                signed_in(client)
                uploaded = self.upload(client, SOURCE_TEXT)
                uploaded.raise_for_status()
                task_id = uploaded.json()["id"]
                source = bridge.corpus(task_id)["sources"][0]
                evidence.update(evidence_id=source["blocks"][0]["block_id"], source_id=source["source_id"])
                client.post(f"/api/tasks/{task_id}/start").raise_for_status()
                task = self.settled(app.state.store, task_id)
                self.assertEqual(task["status"], "completed", task)
                self.assertEqual(len({task_id, task["thread_id"], task["run_id"]}), 3)
                first = client.get(f"/api/tasks/{task_id}").json()
                self.assertTrue(first["delivery"]["content_accepted"])
                self.assertFalse(first["delivery"].get("final_acceptance", False))
                self.assertEqual(first["delivery"]["layout_status"], "not_rendered")
                pending = client.post(f"/api/tasks/{task_id}/layout/render").json()
                proof = {"revision": pending["revision"], "pdf_sha256": pending["pdf_sha256"], "inspected_pages": [1]}
                self.assertEqual(client.post(f"/api/tasks/{task_id}/layout/confirm",
                                             json={**proof, "pdf_sha256": "0" * 64}).status_code, 422)
                client.post(f"/api/tasks/{task_id}/layout/confirm", json=proof).raise_for_status()
                done = self.settled(app.state.store, task_id)
                self.assertEqual(done["status"], "completed", done)
                self.assertEqual(done["run_id"], task["run_id"])
                self.assertEqual(done["usage"], task["usage"])
                detail = client.get(f"/api/tasks/{task_id}").json()
                self.assertTrue(detail["delivery"]["final_acceptance"])
                self.assertTrue(all(item["executor"]["mode"] == "isolated" for item in detail["audit"]))
                self.assertTrue(all(item["executor"]["writer_context_id"] != item["executor"]["context_id"]
                                    for item in detail["audit"]))
                events = client.get(f"/api/tasks/{task_id}/trace/export").text
                self.assertNotIn(SOURCE_TEXT, events)
                self.assertEqual(events.count('"kind": "packet_saved"'), 5)
                self.assertIn('"kind": "delegated"', events)
                self.assertIn('"expert": "research-expert"', events)
                self.assertIn('"error_type": "invalid_model_output"', events)
                self.assertEqual(client.get(f"/api/tasks/{task_id}/download").status_code, 200)
                # 人工修订仅提交一段，版面状态随新稿失效，运行标识按既有规则另建。
                client.post(f"/api/tasks/{task_id}/revise", json={"instructions": "补充说明材料覆盖范围"}).raise_for_status()
                revised = self.settled(app.state.store, task_id)
                self.assertEqual(revised["status"], "completed", revised)
                self.assertNotEqual(revised["run_id"], done["run_id"])
                self.assertEqual(revised["thread_id"], done["thread_id"])
                current = client.get(f"/api/tasks/{task_id}").json()
                self.assertIn("本次补充", current["report"]["chapters"][0]["paragraphs"][0]["text"])
                self.assertEqual(current["delivery"]["layout_status"], "not_rendered")
                self.assertFalse(current["delivery"].get("final_acceptance", False))
                self.assertEqual(client.post(f"/api/tasks/{task_id}/layout/confirm", json=proof).status_code, 422)

    def test_empty_material_and_budget_are_explicit(self):
        """无证据不能启动，过低预算不能调用模型或伪造完成状态。"""
        with tempfile.TemporaryDirectory() as root, TestClient(create_app(
            root, model_factory=lambda key, settings: ScriptedResearchModel(evidence_id="", source_id=""),
        )) as client:
            signed_in(client, quota=20)
            self.assertEqual(self.upload(client, "").status_code, 422)
            self.assertEqual(client.put("/api/settings", json={"max_tokens": 20}).status_code, 403)
            task_id = self.upload(client, SOURCE_TEXT).json()["id"]
            client.post(f"/api/tasks/{task_id}/start").raise_for_status()
            task = self.settled(client.app.state.store, task_id)
            self.assertEqual((task["status"], task["error_type"]), ("paused", "quota_task"), task)
            self.assertEqual(task["usage"]["calls"], 0)
            self.assertEqual(client.get(f"/api/tasks/{task_id}/download").status_code, 404)

    def test_source_layout_normalization_remains_unambiguous(self):
        """PDF 空白差异映射回原文，实质改写或多个候选都不能自动绑定。"""
        runner = ResearchRunner(None, None)
        body = "Water use was\n322 Bgal/d in 2015."
        start, end = runner.locate_source(body, "Water use was 322 Bgal/d")
        self.assertEqual(body[start:end], "Water use was\n322 Bgal/d")
        for original, selected in [(body, "Water use was 323 Bgal/d"), ("a b a\nb", "ab")]:
            with self.assertRaises(AnchorError):
                runner.locate_source(original, selected)

    def test_forward_segments_keep_text_and_bind_only_their_own_numbers(self):
        """同一引文中的两句按各自原文复算，保留引号、小数、空行和引文外的分析。"""
        from app.backend.research.research_workflow import claim_problems, claim_records

        prefix, first, second, suffix = "记录如下\n", "“甲组为3.5秒；", "乙组为7秒。”", "\n仅限室内。"
        body = prefix + first + second + suffix
        original = "甲组为3.5秒。乙组为7秒。"
        block = {"block_id": "e1", "role": "reference", "text": original}
        source = {"source_id": "s1", "role": "reference", "blocks": [block]}
        runner = ResearchRunner(None, SimpleNamespace(corpus=lambda task_id: {"sources": [source]}))
        paragraph = {"text": body, "finding_ids": [], "citations": [
            {"start": len(prefix), "text": first + second, "evidence_ids": ["e1"]}]}
        data = {"paragraph": paragraph, "evidence": [
            {"evidence_id": "e1", "text": original, "total_chars": len(original)}]}
        saved = copy.deepcopy(data)
        context = runner.forward_context(data)
        self.assertEqual(data, saved)
        self.assertNotIn("text", context["data"]["paragraph"])
        parts = context["body_segments"]
        self.assertEqual([p["text"] for p in parts], [prefix, first, second, suffix])
        self.assertEqual([p["citations"] for p in parts], [[], [1], [1], []])
        passages = context["data"]["evidence"][0]["passages"]
        answer = {"claims": [{"kind": "fact", "verdict": "supported", "segment_id": p["segment_id"],
                               "finding_ids": [], "numeric": [], "evidence": [
                                   {"evidence_id": "e1", "passage_id": ref["passage_id"], "relation": "supports"}]}
                              for p, ref in zip(parts[1:3], passages, strict=True)]}
        asyncio.run(runner.bind_anchors("offline", {"kind": "forward", "data": data}, answer))
        records = claim_records({"task": {}, "research": None}, "p1", paragraph, answer["claims"], {"e1": block})
        self.assertEqual([c["quote"] for c in records], [first, second])
        self.assertEqual([[r["status"] for r in c["numeric_results"]] for c in records], [["pass"], ["pass"]])
        self.assertEqual(claim_problems({"target": "p1", "claims": records}, paragraph), [])

    def test_evidence_excerpt_preserves_absolute_resume_offset(self):
        """按预载或工具限长截断时，从已呈现末端补读，坐标仍以完整原文为准。"""
        runner = ResearchRunner(None, None)
        text = "第一项为3秒。第二项为7秒。"
        entry = {"evidence_id": "e1", "text": text, "total_chars": len(text)}
        cut = text.index("第二")
        for excerpt in (runner.evidence_excerpt(entry, cut), runner.evidence_excerpt({**entry, "text": text[:cut]})):
            self.assertNotIn("text", excerpt)
            self.assertNotIn("whole_passage_id", excerpt)
            self.assertEqual(excerpt["next_offset"], cut)
            tail = runner.passages(text[cut:], excerpt["next_offset"])
            self.assertEqual(tail[0]["passage_id"], f"span:{cut}:{len(text)}")
            self.assertEqual("".join(p["text"] for p in excerpt["passages"] + tail), text)
        self.assertIsNone(runner.evidence_excerpt(entry)["next_offset"])
        self.assertEqual(runner.evidence_excerpt(entry)["whole_passage_id"], f"span:0:{len(text)}")

    def test_repair_reuses_claim_feedback_without_merging_disagreements(self):
        """一条主张的两个问题共享反馈，原句相同的反对意见仍单独传给修订作者。"""
        from app.backend.research.contracts import schema

        claims = [{"claim_id": "a", "quote": SOURCE_TEXT, "verdict": "qualified", "reason": "限室内"},
                  {"claim_id": "b", "quote": SOURCE_TEXT, "verdict": "contradicted", "reason": "另一记录为室外"}]
        issues = [{"target": "p1", "claim_id": "a", "code": "missing_limitation"},
                  {"target": "p1", "claim_id": "a", "code": "numeric_undetermined", "detail": {"code": "invalid_span"}},
                  {"target": "p1", "claim_id": "b", "code": "semantic_contradicted"}]
        packet = {"kind": "report", "target": "report", "packet_id": "packet", "data": {
            "task": {"min_length": 100}, "current_report": {"title": "测量"}, "issues": issues}}
        state = {"task_id": "offline", "packet": packet}
        bridge = SimpleNamespace(artifact=Mock(return_value={"data": claims}))
        runner = ResearchRunner(Mock(), bridge, model_factory=Mock())
        runner.definitions = schema()["$defs"]
        runner.timing["offline"] = (time.monotonic(), 0)
        actions = asyncio.run(runner.repair(state))["repair_actions"]
        expected = [{**issue, "action": action} for issue, action in zip(issues, ["rewrite", "recalculate", "rewrite"])]
        self.assertEqual(actions, expected)
        # 模拟带有重复主张详情的旧检查点，捕获进入模型之前的实际 JSON。
        state["repair_actions"] = [{**action, "quote": SOURCE_TEXT} for action in actions]
        agent = SimpleNamespace(aget_state=AsyncMock(return_value=SimpleNamespace(values={}, next=())),
                                ainvoke=AsyncMock(return_value={"structured_response": {"updates": []}}))
        with patch.object(runner, "build_agent", return_value=agent):
            asyncio.run(runner.run_agent(state, packet, {"thread_id": "thread", "run_settings": {}}))
        sent = json.loads(agent.ainvoke.await_args.args[0]["messages"][0]["content"])
        bridge.artifact.assert_called_once_with("offline", kind="claims")
        self.assertEqual(sent["revision_feedback"], claims)
        self.assertEqual(sent["repair_actions"], expected)
        self.assertNotIn("issues", sent["data"])

    def test_direct_quantity_completion_requires_unique_selected_source(self):
        """仅为模型已选支持原文中的唯一同值补直接复核，缺证和歧义仍保留待审。"""
        runner = ResearchRunner(None, None)
        body, original = "取水量下降9%。", "withdrawals decreased 9 percent."
        claim = {"kind": "fact", "verdict": "supported", "quote": body, "start": 0, "end": len(body),
                 "numeric": [], "evidence": [{"evidence_id": "e1", "relation": "supports",
                                              "start": 0, "end": len(original)}]}
        runner.complete_direct_quantities(claim, body, {"e1": original})
        self.assertEqual(len(claim["numeric"]), 1)
        self.assertEqual(body[claim["numeric"][0]["reported"]["start"]:claim["numeric"][0]["reported"]["end"]], "9%")
        for source in ["withdrawals decreased 7 percent.", "9 percent and 9 percent."]:
            pending = copy.deepcopy(claim)
            pending["numeric"] = []
            pending["evidence"][0]["end"] = len(source)
            runner.complete_direct_quantities(pending, body, {"e1": source})
            self.assertEqual(pending["numeric"], [])

    def test_direct_excel_quantity_uses_real_cell_and_header(self):
        """直接数量可绑定表格单元格及其表头，避免要求模型手算表头字符坐标。"""
        runner = ResearchRunner(None, None)
        body, original = "年研发投入为1478万元。", "年研发投入(万元)\n1478"
        block = {"text": original, "role": "reference", "locator": {"cells": [
            {"coordinate": "H74", "value": "1478", "header": "年研发投入(万元)", "number_format": "General"}]}}
        claim = {"kind": "fact", "verdict": "supported", "quote": body, "start": 0, "end": len(body),
                 "numeric": [], "evidence": [{"evidence_id": "e1", "relation": "supports", "start": 0, "end": len(original)}]}
        runner.complete_direct_quantities(claim, body, {"e1": original}, {"e1": block})
        self.assertEqual(claim["numeric"][0]["inputs"][0]["cell"], "H74")
        self.assertEqual(claim["numeric"][0]["inputs"][0]["unit_start"], 6)

    def test_analysis_inherits_registered_ids_without_changing_verdict(self):
        """宿主补齐段落已有认识标识，同时保留独立审阅的不支持判断。"""
        body = "据此，本材料只说明局部环境。"
        runner = ResearchRunner(None, SimpleNamespace(corpus=lambda task_id: {"sources": []}))
        packet = {"kind": "forward", "data": {"paragraph": {"text": body, "finding_ids": ["f1"]}}}
        answer = {"claims": [{"kind": "analysis", "quote": body, "finding_ids": [], "verdict": "unsupported",
                              "numeric": [], "evidence": []}]}
        asyncio.run(runner.bind_anchors("offline", packet, answer))
        self.assertEqual(answer["claims"][0]["finding_ids"], ["f1"])
        self.assertEqual(answer["claims"][0]["verdict"], "unsupported")

    def test_passage_selection_registers_original_text(self):
        """选择程序片段后只登记该片段原文，模型额外抄写的quote不会替换原件。"""
        source = {"source_id": "s1", "role": "reference", "blocks": [{"block_id": "e1", "text": "2024年底记录。"}]}
        runner = ResearchRunner(None, SimpleNamespace(corpus=lambda task_id: {"sources": [source]}))
        ref = {"evidence_id": "e1", "passage_id": "span:0:9", "quote": "2024底记录。", "relation": "supports"}
        answer = {"plan": {"questions": [{"id": "q1"}]}, "findings": [{"question_id": "q1", "evidence": [ref]}]}
        asyncio.run(runner.bind_anchors("offline", {"kind": "research"}, answer))
        self.assertEqual(ref["quote"], source["blocks"][0]["text"])
        self.assertEqual(answer["plan"]["questions"][0]["source_ids"], ["s1"])

    def test_body_segment_selection_registers_current_report_text(self):
        """审阅选择正文片段后由宿主绑定实际稿件，保留审阅者的否定结论。"""
        body = "目前资料不足以支持扩展判断。"
        runner = ResearchRunner(None, SimpleNamespace(corpus=lambda task_id: {"sources": []}))
        packet = {"kind": "forward", "data": {"paragraph": {"text": body, "finding_ids": ["f1"]}}}
        answer = {"claims": [{"kind": "analysis", "segment_id": f"body:0:{len(body)}", "quote": "多余改写",
                              "finding_ids": [], "verdict": "unsupported", "numeric": [], "evidence": []}]}
        asyncio.run(runner.bind_anchors("offline", packet, answer))
        self.assertEqual(answer["claims"][0]["quote"], body)
        self.assertEqual(answer["claims"][0]["verdict"], "unsupported")

    def test_quantity_binding_failure_preserves_audit_with_explicit_issue(self):
        """复算无法定位时返回待修记录，保留同包其余审阅及原模型判断。"""
        source = {"source_id": "s1", "role": "reference", "blocks": [{"block_id": "e1", "text": SOURCE_TEXT}]}
        runner = ResearchRunner(None, SimpleNamespace(corpus=lambda task_id: {"sources": [source]}))
        body = "等待时间为3秒。"
        packet = {"kind": "forward", "data": {"paragraph": {"text": body, "finding_ids": ["f1"]}}}
        answer = {"claims": [{"kind": "fact", "quote": body, "finding_ids": [], "verdict": "supported", "evidence": [
            {"evidence_id": "e1", "passage_id": f"span:0:{len(SOURCE_TEXT)}", "relation": "supports"}], "numeric": [
                {"operation": "direct", "reported": {"literal": "3秒", "value": "3", "unit": "秒"},
                 "inputs": [{"evidence_id": "e1", "value": "4", "unit": "秒", "literal": "4秒"}]}]}]}
        asyncio.run(runner.bind_anchors("offline", packet, answer))
        self.assertEqual(answer["claims"][0]["verdict"], "supported")
        self.assertEqual(answer["claims"][0]["binding_errors"][0]["code"], "numeric_binding_invalid")

    def test_direct_interval_has_one_check_and_retains_mismatched_declarations(self):
        """两端和单位均匹配的直接区间只登记一次，错误的选区、单位和声明仍须修复。"""
        from app.backend.research.research_workflow import _check_quantity_coverage

        text, body = "实验中加速1.5-2.5倍。", "加速1.5至2.5倍。"
        source = {"source_id": "s1", "role": "reference", "blocks": [{"block_id": "e", "text": text}]}
        runner = ResearchRunner(None, SimpleNamespace(corpus=lambda task_id: {"sources": [source]}))
        packet = {"kind": "forward", "data": {"paragraph": {"text": body}}}
        passage = f"span:0:{len(text)}"

        def bind(**overrides):
            supplied = {"evidence_id": "e", "passage_id": passage, "literal": "1.5-2.5倍",
                        "value": "1.5", "unit": "倍", **overrides}
            claim = {"kind": "fact", "quote": body, "verdict": "supported",
                     "evidence": [{"evidence_id": "e", "passage_id": passage, "relation": "supports"}],
                     "numeric": [{"operation": "direct", "inputs": [supplied],
                                  "reported": {"literal": "1.5至2.5倍", "value": "1.5-2.5", "unit": "倍"}}]}
            asyncio.run(runner.bind_anchors("offline", packet, {"claims": [claim]}))
            return claim

        claim = bind()
        self.assertNotIn("binding_errors", claim)
        self.assertEqual(claim["numeric"], [])
        claim["numeric_results"] = []
        _check_quantity_coverage([claim])
        result, = claim["numeric_results"]
        self.assertEqual(result["code"], "numeric_interval_consistent")
        self.assertEqual(text[result["start"]:result["end"]], "1.5-2.5倍")
        for change in ({"value": "1.7"}, {"unit": "秒"}, {"literal": "1.5"},
                       {"literal": "1.5-3.5倍"}, {"passage_id": "span:0:2"}, {"evidence_id": "other"}):
            with self.subTest(change=change):
                self.assertEqual(bind(**change)["binding_errors"][0]["code"], "numeric_binding_invalid")

    def test_explicit_pdf_year_quantity_keeps_selected_row_header_and_scope(self):
        """年度行的裸数要回查同一选区的单位，不能借用别年、别表或选区外的列名。"""
        from app.backend.research.verification import check_numeric

        rows = [["年度", "营收（万元）", "备注"], ["2023", "31", "实测"], ["2024（预计）", "42", "估计"]]
        text = "表一\n" + "\n".join(" ".join(row) for row in rows)
        block = {"text": text, "locator": {"kind": "pdf_page", "tables": [{"headers": rows[0], "rows": rows}]}}
        runner = ResearchRunner(None, None)
        source = {"evidence_id": "s", "start": 0, "end": len(text), "relation": "supports"}
        body = "2024年预计营收42万元。"

        def bind(line=body, ref=source, **overrides):
            item = {"evidence_id": "s", "value": "42", "unit": "万元", "passage_id": f"span:0:{len(text)}",
                    "scope": {"metric": "营收", "period": "2024（预计）"}, "literal": "2024（预计） 42", **overrides}
            spec = {"operation": "direct", "reported": {"value": "42", "unit": "万元", "literal": line[:-1]},
                    "inputs": [item]}
            runner.bind_quantity(spec, line, {"s": text}, references=[ref], block_records={"s": block})
            return spec

        spec = bind()
        item, = spec["inputs"]
        self.assertEqual(text[item["start"]:item["end"]], "42")
        self.assertEqual(text[item["unit_start"]:item["unit_end"]], "万元")
        self.assertEqual(item["scope"], {"metric": "营收", "period": "2024（预计）"})
        self.assertEqual(check_numeric(spec, {"s": block}, body)["status"], "pass")
        item["scope"]["period"] = "2023"
        self.assertEqual(check_numeric(spec, {"s": block}, body)["code"], "invalid_anchor")
        for change in ({"scope": {"period": "2023"}}, {"line": "2023年营收42万元。"}, {"value": "24"},
                       {"unit": "亿元"}, {"literal": "2023 31"}, {"ref": dict(source, start=text.index("2023"))},
                       {"passage_id": f"span:{text.index('2023')}:{len(text)}"}, {"unit_start": 2, "unit_end": 4},
                       {"ref": dict(source, relation="contradicts")}):
            with self.subTest(change=change), self.assertRaises(AnchorError):
                bind(**change)

    def test_material_id_can_only_resolve_to_one_viewed_evidence(self):
        """材料编号误填只允许在本包唯一已呈现的原文中纠正，多候选必须重新选择。"""
        source = {"source_id": "s1", "role": "reference", "blocks": [
            {"block_id": "s1:p1", "text": SOURCE_TEXT}, {"block_id": "s1:p2", "text": SOURCE_TEXT}]}
        bridge = SimpleNamespace(corpus=lambda task_id: {"sources": [source]},
                                 evidence_scope=lambda task_id, packet_id: ["s1:p1"])
        runner = ResearchRunner(None, bridge)
        packet = {"kind": "research", "packet_id": "packet"}
        answer = {"plan": {"questions": [{"id": "q1"}]}, "findings": [{"question_id": "q1", "evidence": [
            {"evidence_id": "s1", "passage_id": f"span:0:{len(SOURCE_TEXT)}", "relation": "supports"}]}]}
        asyncio.run(runner.bind_anchors("offline", packet, answer))
        self.assertEqual(answer["findings"][0]["evidence"][0]["evidence_id"], "s1:p1")
        bridge.evidence_scope = lambda task_id, packet_id: ["s1:p1", "s1:p2"]
        answer["findings"][0]["evidence"][0] = {"evidence_id": "s1", "passage_id": f"span:0:{len(SOURCE_TEXT)}"}
        with self.assertRaises(AnchorError):
            asyncio.run(runner.bind_anchors("offline", packet, answer))

    def test_long_chapter_draft_survives_service_restart(self):
        """第二章调用时暂停并重启，第一章检查点复用且完整报告只登记一次。"""
        with tempfile.TemporaryDirectory() as root:
            evidence, paused = {}, []
            app = create_app(root, model_factory=lambda key, settings: ChapterResearchModel(
                **evidence, pause_callback=lambda: (paused.append(True), app.state.store.request_pause(task_id))
                if not paused else None))
            with TestClient(app) as client:
                signed_in(client)
                task_id = self.upload(client, SOURCE_TEXT).json()["id"]
                # 此测试只改变任务目标，不从历史正文注入草稿。
                app.state.store.update(task_id, min_chars=2200)
                source = app.state.bridge.corpus(task_id)["sources"][0]
                evidence.update(evidence_id=source["blocks"][0]["block_id"], source_id=source["source_id"])
                # 任务已解析，领域约束也同步为本次长文目标。
                from app.backend.research.run_store import RunStore
                domain = RunStore(app.state.store.run_dir(task_id) / "v5")
                with domain.transaction(write=True) as connection:
                    revision, state = domain.load(connection)
                    state["task"]["min_length"] = 2200
                    domain.save(connection, revision + 1, state, "test_length", {})
                client.post(f"/api/tasks/{task_id}/start").raise_for_status()
                before = self.settled(app.state.store, task_id)
                self.assertEqual(before["status"], "paused", before)
                self.assertIsNone(app.state.bridge.artifact(task_id, "report")["data"])
            restored = create_app(root, model_factory=lambda key, settings: ChapterResearchModel(**evidence))
            with TestClient(restored) as client:
                signed_in(client)
                client.post(f"/api/tasks/{task_id}/resume").raise_for_status()
                after = self.settled(restored.state.store, task_id)
                self.assertEqual(after["status"], "completed", after)
                self.assertEqual(before["run_id"], after["run_id"])
                report = restored.state.bridge.artifact(task_id, "report")["data"]
                self.assertEqual([chapter["chapter_id"] for chapter in report["chapters"]], ["ch1", "ch2"])
                events = restored.state.store.events(task_id, after=0, limit=1000)
                self.assertEqual(sum(item["kind"] == "chapter_drafted" for item in events), 1)
                self.assertEqual(sum(item["kind"] == "packet_saved" and item.get("packet_kind") == "report"
                                     for item in events), 1)


class ChapterResearchModel(ScriptedResearchModel):
    """产生可恢复的两章长报告，其余科研和独立审阅继续走真实 SDK。"""

    pause_callback: Any = None

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        """只扩展写作分章输入，第二章可在返回前发起真实暂停请求。"""
        user = next(item.content for item in messages if isinstance(item, HumanMessage))
        try:
            data = json.loads(user)
        except json.JSONDecodeError:
            return super()._generate(messages, stop, run_manager, **kwargs)
        if data["kind"] == "report":
            scope = data["data"]["writing_scope"]
            if scope["chapter_id"] == "ch2" and self.pause_callback:
                self.pause_callback()
            body = REPORT_TEXT + "本段仅说明当前材料所能支持的解释范围。" * 70
            result = {"report": {"title": "测量条件研究", "chapters": [{"chapter_id": scope["chapter_id"],
                "title": scope["title"], "paragraphs": [{"paragraph_id": scope["chapter_id"] + ".p1", "role": "body",
                "finding_ids": ["f1" if scope["chapter_id"] == "ch1" else "f2"], "segments": [
                    {"text": body[:FIRST_SENTENCE], "evidence_ids": [self.evidence_id]},
                    {"text": body[FIRST_SENTENCE:], "evidence_ids": []}]}]}]}}
            message = AIMessage(content="", tool_calls=[{"name": "YanxuWorkResult", "args": result, "id": "chapter-result"}],
                                usage_metadata={"input_tokens": 1000, "output_tokens": 50, "total_tokens": 1050})
            return ChatResult(generations=[ChatGeneration(message=message)])
        response = super()._generate(messages, stop, run_manager, **kwargs)
        for call in response.generations[0].message.tool_calls:
            if data["kind"] == "research" and call["name"] == "YanxuWorkResult":
                call["args"]["plan"]["chapters"] = [{"chapter_id": "ch1", "title": "室内条件"},
                                                       {"chapter_id": "ch2", "title": "解释范围"}]
                # 每章均需有实际研究问题和原文依据，才能进入本测试关注的写作暂停点。
                call["args"]["plan"]["questions"].append(
                    {"id": "q2", "question": "记录能支持什么范围的解释？",
                     "source_ids": [self.source_id], "chapter_id": "ch2"})
                call["args"]["findings"].append({**copy.deepcopy(call["args"]["findings"][0]),
                                                 "id": "f2", "question_id": "q2", "statement": "结论仅适用室内测量。"})
        return response
