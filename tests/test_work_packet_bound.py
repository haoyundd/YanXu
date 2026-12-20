"""经真实 Deep Agents SDK 验证隐藏工具的执行边界与有限收口。"""

import unittest
from unittest.mock import patch

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from pydantic import PrivateAttr
from langchain_deepseek import ChatDeepSeek

from app.backend.agent.research import EVIDENCE_TURNS, MissingResult, ResearchChatDeepSeek, ResearchRunner
from app.backend.research.contracts import schema


class HiddenToolModel(BaseChatModel):
    """故意调用已隐藏工具，模拟真实服务依据历史消息继续取证的响应。"""

    persist: bool = False
    unknown_expert: bool = False
    _bindings: list = PrivateAttr(default_factory=list)
    _calls: int = PrivateAttr(default=0)

    @property
    def _llm_type(self):
        """显式标明离线模型，测试不会创建网络客户端。"""
        return "offline-hidden-tool"

    def bind_tools(self, tools, **kwargs):
        """记录 SDK 实际绑定的工具，验证后续中间件没有重新暴露读取能力。"""
        names = [entry.name if hasattr(entry, "name") else entry.get("name", entry.get("function", {}).get("name"))
                 for entry in tools]
        self._bindings.append((names, kwargs.get("tool_choice")))
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        """首轮返回隐藏读取，随后提交结果或持续读直到执行器有限停止。"""
        self._calls += 1
        if self.unknown_expert and self._calls == 1:
            name, args = "task", {"subagent_type": "data_analyst", "description": "复核表中汇总口径。"}
        elif self.persist or self._calls == 1:
            name, args = "read_evidence", {"evidence": "offline-evidence"}
        else:
            name = "YanxuWorkResult"
            args = {"plan": {"question": "材料说明什么？", "questions": [{"id": "q1", "question": "测量范围？",
                "source_ids": ["source1"], "chapter_id": "ch1"}]}, "findings": [{"id": "f1", "question_id": "q1",
                "statement": "仅限室内测量", "conditions": "限于提供的记录", "evidence": [{"evidence_id": "e1",
                    "passage_id": "span:0:5", "relation": "supports", "attribution": ""}]}]}
        message = AIMessage(content="", tool_calls=[{"id": f"probe-{self._calls}", "name": name, "args": args}])
        return ChatResult(generations=[ChatGeneration(message=message)])


class WorkPacketBoundTests(unittest.IsolatedAsyncioTestCase):
    """使用与应用相同的 build_agent 和结构化输出链路测试工具边界。"""

    def _agent(self, model):
        """建立真实 SDK 图，仅将读取函数替换为可计数的离线实现。"""
        executed = []

        @tool
        async def read_evidence(evidence: str) -> dict:
            """记录是否真正执行了材料读取，不访问任何实际任务。"""
            executed.append(evidence)
            return {"evidence": "offline only"}

        runner = ResearchRunner(None, None)
        runner.definitions = schema()["$defs"]
        return runner.build_agent(model, [read_evidence], "research"), executed

    @staticmethod
    def _history(turns):
        """构造已被保存并正确配对的模型/工具消息，模拟 Checkpoint 恢复。"""
        messages = [HumanMessage(content="仅进行离线 SDK 收口测试。")]
        for index in range(turns):
            identifier = f"previous-{index}"
            messages.extend([AIMessage(content="", tool_calls=[{"id": identifier, "name": "read_evidence",
                              "args": {"evidence": "previous"}}]),
                             ToolMessage(content="previous offline evidence", tool_call_id=identifier)])
        return {"messages": messages}

    async def test_unknown_expert_can_be_corrected_before_dispatch(self):
        """不存在的专家不得执行或中断任务，调用方收到本包可用的真实角色。"""
        model = HiddenToolModel(unknown_expert=True)
        graph, executed = self._agent(model)
        result = await graph.ainvoke(self._history(0), {"recursion_limit": 20})
        self.assertEqual(executed, [])
        self.assertEqual(model._calls, 2)
        errors = [m.content for m in result["messages"] if isinstance(m, ToolMessage) and m.status == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIn("research-expert", errors[0])
        self.assertTrue(result["structured_response"])

    async def test_hidden_tool_is_rejected_then_structured_result_can_finish(self):
        """目录只剩成果工具时，隐藏读取不执行，模型仍能在下一轮正常提交。"""
        model = HiddenToolModel()
        graph, executed = self._agent(model)
        result = await graph.ainvoke(self._history(EVIDENCE_TURNS["research"]), {"recursion_limit": 20})
        self.assertEqual(executed, [])
        self.assertEqual(model._calls, 2)
        self.assertTrue(result["structured_response"])
        self.assertTrue(all(names == ["YanxuWorkResult"] for names, _ in model._bindings), model._bindings)
        self.assertTrue(any(isinstance(message, ToolMessage) and message.status == "error"
                            for message in result["messages"]))

    async def test_persistent_hidden_calls_stop_within_four_model_turns(self):
        """不服从收口的响应最多经历四轮，全部隐藏工具均不执行。"""
        model = HiddenToolModel(persist=True)
        graph, executed = self._agent(model)
        with self.assertRaises(MissingResult):
            await graph.ainvoke(self._history(EVIDENCE_TURNS["research"]), {"recursion_limit": 40})
        self.assertEqual(executed, [])
        self.assertEqual(model._calls, 4)

    async def test_last_allowed_evidence_round_still_executes(self):
        """预算内最后一轮真实取证可用，避免提前一轮截断正常科研任务。"""
        model = HiddenToolModel()
        graph, executed = self._agent(model)
        result = await graph.ainvoke(self._history(EVIDENCE_TURNS["research"] - 1), {"recursion_limit": 20})
        self.assertEqual(executed, ["offline-evidence"])
        self.assertTrue(result["structured_response"])

    async def test_resumed_exhausted_history_does_not_reset_limit(self):
        """已经超限的 Checkpoint 消息恢复后立即停止，不重新获得取证轮次。"""
        model = HiddenToolModel(persist=True)
        graph, executed = self._agent(model)
        with self.assertRaises(MissingResult):
            await graph.ainvoke(self._history(EVIDENCE_TURNS["research"] + 4), {"recursion_limit": 20})
        self.assertEqual(model._calls, 0)
        self.assertEqual(executed, [])


class DeepSeekClosingBindingTests(unittest.TestCase):
    """只检查供应商适配器传参，不建立客户端或调用真实模型。"""

    def test_single_result_tool_forces_the_named_function(self):
        """SDK 的 any 在单一成果工具场景被改为指定函数并关闭并行工具。"""
        model = ResearchChatDeepSeek.model_construct()
        result = {"type": "function", "function": {"name": "YanxuWorkResult", "parameters": {"type": "object"}}}
        with patch.object(ChatDeepSeek, "bind_tools", return_value="offline-binding") as parent:
            bound = model.bind_tools([result], tool_choice="any")
        self.assertEqual(bound, "offline-binding")
        self.assertEqual(parent.call_args.kwargs["tool_choice"],
                         {"type": "function", "function": {"name": "YanxuWorkResult"}})
        self.assertFalse(parent.call_args.kwargs["parallel_tool_calls"])

    def test_evidence_stage_keeps_normal_tool_choice(self):
        """正常取证或多工具阶段保持原调用策略，不强制提前交付。"""
        model = ResearchChatDeepSeek.model_construct()
        reader = {"type": "function", "function": {"name": "read_evidence"}}
        result = {"type": "function", "function": {"name": "YanxuWorkResult"}}
        for tools in ([reader], [reader, result]):
            with self.subTest(tools=tools), patch.object(ChatDeepSeek, "bind_tools", return_value="offline-binding") as parent:
                model.bind_tools(tools, tool_choice="any")
            self.assertEqual(parent.call_args.kwargs, {"tool_choice": "any"})
