"""研序助手本地问答、模型替身、会话与中断回归。"""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessageChunk

from app.backend.chat.context import Question, Selection, checked_selection
from app.backend.chat.storage import ChatStore, MAX_TOKENS
from app.backend.main import create_app
from test_v2_workspace import upload
from auth_support import signed_in


class StreamModel:
    """流式假模型仅记录宿主提供的上下文，绝不访问外部网络。"""
    def __init__(self, wait=False):
        self.requests = []
        self.wait = wait

    async def astream(self, messages, **kwargs):
        self.requests.append((messages, kwargs))
        yield AIMessageChunk(content="原件注明")
        if self.wait:
            await asyncio.Event().wait()
        yield AIMessageChunk(content="室内。", usage_metadata={"input_tokens": 101, "output_tokens": 5, "total_tokens": 106})


class ChatApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.fake = StreamModel()
        self.factory = Mock(return_value=self.fake)
        self.app = create_app(temp.name, chat_model_factory=self.factory)
        self.client = self.enterContext(TestClient(self.app))
        signed_in(self.client, quota=MAX_TOKENS)
        self.tid = upload(self.client)
        self.route = "/api/tasks/" + self.tid
        self.cid = self.client.post(self.route + "/conversations").json()["id"]
        self.view = self.app.state.workspace.snapshot(self.tid)
        self.eid = next(iter(self.view.blocks))

    def ask(self, text, **options):
        data = {"conversation_id": self.cid, "message": text, **options}
        result = self.client.post(self.route + "/chat/stream", json=data)
        result.raise_for_status()
        events = [json.loads(line) for line in result.iter_lines()]
        self.assertEqual(events[0]["type"], "start")
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(events[-1]["answer"]["text"], "".join(e["text"] for e in events if e["type"] == "delta"))
        return events[-1]

    def test_tasks_and_local_intents(self):
        """本地确定性问题不使用模型，跨任务会话及原文访问被拒绝。"""
        tid2 = upload(self.client, "仅属于其他会话的句子。")
        base2 = "/api/tasks/" + tid2
        for message, expected in [("目前做到哪里了？", "尚未启动"), ("用了多少份材料？", "1 份"),
                                  ("研究启动了吗？", "尚未启动"), ("有哪些参考材料？", "1 份"),
                                  ("已经消耗多少 Token", "科研执行"), ("研究目标是什么", "测量记录"),
                                  ("读取其他任务的证据", "无法读取"), ("材料中是否有 78234.4892 元？", "没有检索到"),
                                  ("帮我修改第五章", "还没有"), ("这个数字怎么复算", "选中")]:
            answer = self.ask(message, use_model=True)["answer"]
            self.assertIn(expected, answer["text"])
            self.assertEqual(answer["mode"], "local")
        self.assertEqual(self.factory.call_count, 0)
        self.assertFalse(self.client.get(base2 + "/conversations").json()["conversations"])
        self.assertEqual(self.client.get(f"{base2}/conversations/{self.cid}/messages").status_code, 404)
        self.assertEqual(self.client.delete(f"{base2}/conversations/{self.cid}").status_code, 404)
        self.assertEqual(self.client.post(base2 + "/chat/stream", json={
            "conversation_id": self.cid, "message": "提问"}).status_code, 404)
        # 同名原件第 1 段会得到相同的相对定位符，仍必须只从当前任务取内容。
        same = next(iter(self.app.state.workspace.snapshot(tid2).blocks))
        self.assertEqual(same, self.eid)
        own = self.ask("原文是什么", selection={"evidence_ids": [same]})["answer"]
        self.assertIn("室内", own["citations"][0]["excerpt"])
        self.assertNotIn("其他会话", str(own))
        for bad in ({"evidence_ids": [same + "-foreign"]},
                    {"claim_id": "fake"}, {"paragraph_id": "missing"}):
            response = self.client.post(self.route + "/chat/stream", json={
                "conversation_id": self.cid, "message": "提问", "selection": bad})
            self.assertEqual(response.status_code, 422)
        self.assertEqual(self.app.state.store.list_runs(self.tid), [])

    def test_quantity_and_correction_are_queries(self):
        """一位数、错数、原文更正与用户改稿分开处理，不能用相邻的不同数字冒充命中。"""
        for message in ("请查找原文核对这项说法。等待时间更正为3秒。", "有３秒吗？"):
            answer = self.ask(message)["answer"]
            self.assertIsNone(answer["proposal"])
            self.assertEqual(answer["intent"], "search")
            self.assertIn("3秒", answer["citations"][0]["excerpt"])
        answer = self.ask("等待时间是13秒吗？")["answer"]
        self.assertIn("没有检索到", answer["text"])
        self.assertIn("3秒", answer["citations"][0]["excerpt"])
        self.assertEqual(answer["citations"][0]["relation"], "candidate")
        self.assertFalse(self.ask("13秒")["answer"]["citations"])
        self.assertEqual(self.ask("请把第二句改成正式文风")["answer"]["intent"], "proposal")
        self.assertEqual(self.factory.call_count, 0)

    def test_comparison_needs_two_selections_and_global_scope(self):
        """对照保留双方摘录和单位，全局状态回答不保留上一处选区的原句链接。"""
        import io
        from docx import Document
        files = []
        for i, text in enumerate(["2024年样本累计30人次。", "2025年登记受访者有18人。"]):
            doc = Document()
            doc.add_paragraph(text)
            buf = io.BytesIO()
            doc.save(buf)
            files.append(("files", (f"sample{i}.docx", buf.getvalue())))
        task = self.client.post("/api/tasks", files=files, data={"title": "时间与统计对象", "min_chars": 100})
        task.raise_for_status()
        tid = task.json()["id"]
        self.route = "/api/tasks/" + tid
        self.cid = self.client.post(self.route + "/conversations").json()["id"]
        evidence = list(self.app.state.workspace.snapshot(tid).blocks)
        question = "两份材料的统计口径是否一致？"
        self.assertIn("加入对照", self.ask(question)["answer"]["text"])
        answer = self.ask(question, selection={"evidence_ids": evidence})["answer"]
        self.assertIn("30人次", answer["text"])
        self.assertIn("18人", answer["text"])
        self.assertIn("不能断定", answer["text"])
        self.assertEqual(len({r["source_id"] for r in answer["citations"]}), 2)
        global_status = self.ask("进度如何？", selection={"evidence_ids": evidence})["answer"]
        self.assertEqual(global_status["selection"]["evidence_ids"], [])
        self.assertFalse(self.factory.called)

    def test_stream_switch_history_and_separate_budgets(self):
        """仅本轮显式选择模型才发给假模型，清空消息不会更改用量账或科研预算。"""
        self.ask("此前本机内容不得外发12345")
        response = self.ask("这份原件提到什么？", selection={"evidence_ids": [self.eid]}, use_model=True)
        self.assertEqual(response["status"], "complete", response)
        self.assertEqual(response["usage"]["tokens"], 106)
        self.assertEqual(response["answer"]["citations"][0]["evidence_id"], self.eid)
        self.assertEqual(response["answer"]["text"], "原件注明室内。")
        self.assertNotIn("此前本机内容", str(self.fake.requests))
        self.assertNotIn(self.tid, str(self.fake.requests))
        self.assertEqual(self.app.state.store.get(self.tid)["usage"], {"calls": 0, "tokens": 0})
        uri = f"{self.route}/conversations/{self.cid}"
        last = self.client.get(uri + "/messages?limit=2").json()
        self.assertTrue(last["has_more"])
        self.assertEqual(last["messages"][-1]["status"], "complete")
        previous = self.client.get(uri + "/messages?before=" + str(last["messages"][0]["seq"])).json()
        self.assertEqual(len(previous["messages"]), 2)
        self.client.delete(uri).raise_for_status()
        self.assertEqual(self.client.get(uri + "/messages").status_code, 404)
        self.assertEqual(self.client.get(self.route + "/conversations").json()["usage"]["tokens"], 106)
        self.assertEqual(self.app.state.store.get(self.tid)["status"], "ready")

    def test_reservation_limit_and_no_receipt(self):
        self.app.state.chat.store.reserve(self.tid, uuid4().hex, MAX_TOKENS)
        failure = self.ask("解释这份材料", use_model=True, selection={"evidence_ids": [self.eid]})
        self.assertEqual(failure["status"], "failed")
        self.assertEqual(failure["usage"]["reserved"], MAX_TOKENS)
        self.assertEqual(failure["usage"]["tokens"], 0)
        self.assertFalse(self.fake.requests)
        self.assertIn("未收到", self.ask("已用多少 Token")["answer"]["text"])

    def test_codepoint_and_same_word(self):
        """表情、跨行、中文、同词第二次出现与 UTF-16 偏移的反例。"""
        body = "甲🔬3.1%与\n乙3.1%的对照"
        v = self.view
        v.state["report"] = {"chapters": [{"chapter_id": "c", "paragraphs": [{"text": body, "paragraph_id": "p"}]}]}
        first, last = body.index("3.1%"), body.rindex("3.1%")
        for start, end in [(first, first + 4), (last, last + 4), (first, last+4)]:
            sel = checked_selection(v, Selection(paragraph_id="p", start=start, end=end, selected_text=body[start:end]))
            self.assertEqual(sel.start, start)
            self.assertEqual(sel.chapter_id, "c")
        for data in [{}, {"start": last+1, "end": last+5}]:
            with self.assertRaises(ValueError):
                checked_selection(v, Selection(paragraph_id="p", selected_text="3.1%", **data))

    def test_stop_while_waiting_for_model(self):
        """第一段内容刚到达时停止，任务和其他会话不受影响。"""
        async def exercise():
            self.fake.wait = True
            service = self.app.state.chat
            turn = service.prepare(self.tid, Question(conversation_id=self.cid, message="解释原件",
                                                     selection=Selection(evidence_ids=[self.eid]), use_model=True))
            service.begin(turn)
            async for event in service.stream(turn):
                if event["type"] == "delta":
                    with self.assertRaises(KeyError):
                        service.cancel("wrong", turn.rid)
                    service.cancel(self.tid, turn.rid)
            self.assertEqual(event["status"], "stopped")
            self.assertEqual(event["usage"]["unsettled"], 1)
        asyncio.run(asyncio.wait_for(exercise(), 5))
        self.assertEqual(self.app.state.store.get(self.tid)["status"], "ready")
        self.assertEqual(self.app.state.chat.store.messages(self.tid, self.cid)["messages"][-1]["status"], "stopped")


class RecoveryTests(unittest.TestCase):
    def test_recover_only_dead_owner(self):
        """模拟第一进程仍运行和强退两种状态，同一工作台可回读中断记录。"""
        with tempfile.TemporaryDirectory() as root:
            store = ChatStore(Path(root))
            store.startup()
            cid = store.create("a")["id"]
            store.start("a", cid, uuid4().hex, {"text": "问题"}, {"text": ""})
            second = ChatStore(Path(root))
            second.startup()
            self.assertEqual(second.messages("a", cid)["messages"][-1]["status"], "streaming")
            store.lock.release()
            third = ChatStore(Path(root))
            third.startup()
            self.assertEqual(third.messages("a", cid)["messages"][-1]["status"], "interrupted")
            second.shutdown()
            third.shutdown()


if __name__ == "__main__":
    unittest.main()
