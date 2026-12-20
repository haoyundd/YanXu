"""已完成的补正轮次在恢复后不能重复计费，写作约束也不能作为研究依据。"""

import copy
import unittest
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.backend.agent.research import AnchorError, MissingResult, ResearchRunner
from app.backend.research.contracts import schema


class ResearchRecoveryTests(unittest.IsolatedAsyncioTestCase):
    """用任务内两种原件身份和独立的图快照验证恢复分支。"""

    def setUp(self):
        """所有记录只在内存构造，不读取本机凭证和真实任务目录。"""
        self.source = {"source_id": "s", "role": "reference",
                       "blocks": [{"block_id": "s:p1", "text": "仅限室内。"}]}
        self.requirement = {"source_id": "r", "role": "requirements",
                            "blocks": [{"block_id": "r:p1", "text": "请写七章。"}]}
        store, bridge = Mock(), Mock()
        bridge.corpus.return_value = {"sources": [self.source, self.requirement]}
        self.runner = ResearchRunner(store, bridge, model_factory=Mock())
        self.runner.definitions = schema()["$defs"]
        self.runner.timing["t"] = monotonic(), 0
        self.packet = {"kind": "research", "target": "research", "packet_id": "packet", "data": {}}
        self.task = {"thread_id": "thread", "run_settings": {}}

    @staticmethod
    def answer():
        """故意把写作要求也列入研究发现，模拟现场的失败输入。"""
        return {"plan": {"question": "测量条件如何？", "questions": [
            {"id": "q", "question": "在哪里测量？", "source_ids": ["s", "r"], "chapter_id": "ch1"}]},
            "findings": [{"id": key, "question_id": "q", "statement": text, "conditions": "限当前材料",
                          "evidence": [{"evidence_id": key + ":p1", "passage_id": "span:0:5",
                                        "relation": "supports", "attribution": ""}]}
                         for key, text in (("s", "仅限室内。"), ("r", "请写七章。"))]}

    async def test_keep_real_finding_without_importing_instructions(self):
        """约束留在原件中，不能进入事实、来源编号或事件正文。"""
        answer = self.answer()
        await self.runner.bind_anchors("t", self.packet, answer)
        self.assertEqual([item["id"] for item in answer["findings"]], ["s"])
        self.assertEqual(answer["plan"]["questions"][0]["source_ids"], ["s"])
        self.assertEqual(answer["findings"][0]["evidence"][0]["quote"], "仅限室内。")
        event = self.runner.store.event.call_args
        self.assertEqual(event.kwargs["summary"], {"excluded": 1, "retained": 1})
        self.assertNotIn("七章", str(event))

    async def test_reject_only_requirements_and_mixed_evidence(self):
        """没有事实依据或混入约束的单条发现仍需补查，不能删去某条反证后放行。"""
        answer = self.answer()
        direct, note = answer["findings"]
        with self.assertRaisesRegex(AnchorError, "全部研究认识"):
            await self.runner.bind_anchors("t", self.packet, {**answer, "findings": [note]})
        mixed = {**direct, "evidence": direct["evidence"] + note["evidence"]}
        original = copy.deepcopy(mixed)
        with self.assertRaisesRegex(AnchorError, "混入"):
            await self.runner.bind_anchors("t", self.packet, {**answer, "findings": [mixed]})
        self.assertEqual(mixed, original)
        self.runner.store.event.assert_not_called()

    async def test_completed_invalid_then_cached_correction_never_reinvokes(self):
        """没有合法结果且已经结束的轮次只回放错误，补正结果直接取自自己的检查点。"""
        agent = SimpleNamespace(aget_state=AsyncMock(side_effect=[
            SimpleNamespace(values={"messages": ["old"]}, next=()),
            SimpleNamespace(values={"structured_response": self.answer()}, next=())]), ainvoke=AsyncMock())
        with patch.object(self.runner, "build_agent", return_value=agent):
            with self.assertRaises(MissingResult):
                await self.runner.run_agent({"task_id": "t"}, self.packet, self.task)
            result = await self.runner.run_agent({"task_id": "t"}, self.packet, self.task, "按原错误补正", 1)
        self.assertEqual(result, self.answer())
        agent.ainvoke.assert_not_awaited()
        keys = [call.args[0]["configurable"]["thread_id"] for call in agent.aget_state.await_args_list]
        self.assertNotEqual(keys[0], keys[1])

    async def test_unfinished_checkpoint_resumes_without_new_input(self):
        """中断在工具后的工作包必须从下一图节点继续，不能视为结束或重发已完成输入。"""
        agent = SimpleNamespace(aget_state=AsyncMock(return_value=SimpleNamespace(
            values={"messages": ["old"]}, next=("model",))),
            ainvoke=AsyncMock(return_value={"structured_response": self.answer()}))
        with patch.object(self.runner, "build_agent", return_value=agent):
            await self.runner.run_agent({"task_id": "t"}, self.packet, self.task)
        self.assertIsNone(agent.ainvoke.await_args.args[0])
