"""验证持久队列、任务控制、Worker 互斥和异常退出恢复。"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.backend.agent.worker import PersistentWorker, WorkerFileLock
from app.backend.storage import Store, V5Store, read_json


class WorkerStoreTests(unittest.TestCase):
    """在独立临时数据库内检查队列状态机和执行版本。"""

    def setUp(self):
        """建立测试所需的空数据目录。"""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = V5Store(folder.name)

    def test_queue_claim_is_atomic(self):
        """两个独立连接争抢一条队列记录时，只能有一个领取成功。"""
        task = self.store.create("并发领取", "", 100)
        original = self.store.enqueue(task["task_id"])
        second = V5Store(self.store.root)
        with self.assertRaises(ValueError):
            second.enqueue(task["task_id"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = [pool.submit(store.claim) for store in (self.store, second)]
            results = [claim.result() for claim in claims]
        claimed = [result for result in results if result is not None]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["run_id"], original["run_id"])
        self.assertEqual(claimed[0]["attempt"], 1)
        self.assertEqual(second.get(task["task_id"])["status"], "running")

    def test_phase_usage_pairs_late_receipts_per_run(self):
        """用量归属调用发起阶段，同名跨度不能跨运行结算，缺失回执不能记作零用量。"""
        task_id = self.store.create("阶段用量", "", 100)["task_id"]
        first = self.store.enqueue(task_id)["run_id"]
        self.store.claim()
        self.store.event(task_id, "packet_ready", "规划", packet_kind="research")
        self.store.event(task_id, "model_start", "并行一", span_id="one")
        self.store.event(task_id, "model_start", "并行二", span_id="two")
        self.store.event(task_id, "packet_ready", "写作", packet_kind="report")
        self.store.event(task_id, "model_start", "撰写", span_id="three")
        self.store.event(task_id, "model_end", "已返回", span_id="three", tokens=20)
        self.store.event(task_id, "model_end", "迟到回执", span_id="one", tokens=10)
        self.store.event(task_id, "model_end", "重复回执", span_id="one", tokens=10)
        self.store.event(task_id, "model_error", "异常无用量", span_id="two", tokens=None)
        self.store.finish(task_id, first, "completed")
        second = self.store.enqueue(task_id, revision_request="复查内容")["run_id"]
        self.store.claim()
        self.store.event(task_id, "model_end", "无对应调用", span_id="two", tokens=500)
        self.store.event(task_id, "model_start", "未进入工作包", span_id="one")
        self.store.event(task_id, "model_end", "零用量", span_id="one", tokens=0)
        self.store.event(task_id, "packet_ready", "审阅", packet_kind="forward")
        self.store.event(task_id, "model_start", "待结算", span_id="review")
        self.store.event(task_id, "model_end", "缺少用量", span_id="review", tokens=None)
        self.store.event(task_id, "packet_ready", "其他工作包", packet_kind="其他内容")
        self.store.event(task_id, "model_start", "执行中", span_id="active")
        self.assertEqual(self.store.phase_usage(task_id), [
            {"run_id": first, "phase": "research", "calls": 2, "tokens": 10, "unsettled": 1},
            {"run_id": first, "phase": "report", "calls": 1, "tokens": 20, "unsettled": 0},
            {"run_id": second, "phase": "unknown", "calls": 2, "tokens": 0, "unsettled": 1},
            {"run_id": second, "phase": "forward", "calls": 1, "tokens": 0, "unsettled": 1},
        ])

    def test_trace_usage_api_reads_entire_task_only(self):
        """聚合跨过事件翻页边界，不泄露其他任务、原始消息或额外字段。"""
        from fastapi.testclient import TestClient
        from app.backend.main import create_app

        task_id = self.store.create("历史审阅", "", 100)["task_id"]
        run_id = self.store.enqueue(task_id)["run_id"]
        task = self.store.claim()
        self.store.event(task_id, "packet_ready", "反向审阅", packet_kind="reverse")
        self.store.event(task_id, "model_start", "不进入用量接口的内容", span_id="a")
        # 在一次事务中填充超过一页的工具事件，避免用数千次磁盘提交拖慢测试。
        with self.store.connect() as connection:
            for _ in range(1001):
                self.store._task_event(connection, task, "tool_end", "工具完成", {"tokens": 999})
        self.store.event(task_id, "model_end", "反审完成", span_id="a", tokens=33)
        self.store.event(task_id, "packet_ready", "全局审阅", packet_kind="global")
        self.store.event(task_id, "model_start", "全局检查", span_id="b")
        self.store.event(task_id, "model_end", "已结算", span_id="b", tokens=44)
        self.store.finish(task_id, run_id, "completed")
        other = self.store.create("独立任务", "", 100)["task_id"]
        other_run = self.store.enqueue(other)["run_id"]
        self.store.claim()
        self.store.event(other, "model_start", "其他任务", span_id="a")
        self.store.event(other, "model_end", "其他任务", span_id="a", tokens=999)
        self.store.finish(other, other_run, "completed")

        with TestClient(create_app(self.store.root)) as client:
            from auth_support import signed_in
            signed_in(client)
            trace = f"/api/tasks/{task_id}/trace"
            self.assertEqual(len(client.get(trace, params={"limit": 1}).json()["events"]), 1)
            response = client.get(trace + "/usage")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"phase_usage": [
                {"run_id": run_id, "phase": "reverse", "calls": 1, "tokens": 33, "unsettled": 0},
                {"run_id": run_id, "phase": "global", "calls": 1, "tokens": 44, "unsettled": 0},
            ]})
            self.assertEqual(client.get(f"/api/tasks/{'0' * 32}/trace/usage").status_code, 404)

    def test_human_resume_retry_and_revision_preserve_identities(self):
        """人工恢复和失败重试保留图线程与 Run，新修订另建执行版本。"""
        task_id = self.store.create("版面复核", "", 100)["task_id"]
        enqueued = self.store.enqueue(task_id)
        run_id, thread_id = enqueued["run_id"], enqueued["thread_id"]
        self.assertEqual(len({task_id, run_id, thread_id}), 3)
        self.store.claim()
        self.store.finish(task_id, run_id, "waiting_human", interrupt={"document": "a"})
        with self.assertRaises(ValueError):
            self.store.enqueue(task_id)
        self.store.enqueue(task_id, resume_input={"approved": True})
        reopened = V5Store(self.store.root)
        resumed = reopened.claim()
        self.assertEqual(resumed["resume_input"], {"approved": True})
        self.assertEqual((resumed["run_id"], resumed["thread_id"], resumed["attempt"]), (run_id, thread_id, 2))
        reopened.update(task_id, resume_input=None, interrupt=None)
        reopened.finish(task_id, run_id, "failed", error="临时故障")
        self.assertEqual(reopened.enqueue(task_id)["run_id"], run_id)
        reopened.claim()
        reopened.finish(task_id, run_id, "completed")
        revised = reopened.enqueue(task_id, revision_request="复核第二章图注")
        self.assertNotEqual(revised["run_id"], run_id)
        self.assertEqual(revised["thread_id"], thread_id)
        self.assertEqual([(run["status"], run["attempt"]) for run in reopened.list_runs(task_id)],
                         [("queued", 0), ("completed", 3)])
        for event in reopened.events(task_id):
            self.assertEqual((event["task_id"], event["thread_id"]), (task_id, thread_id))

    def test_pause_and_cancel_override_late_completion(self):
        """用户控制先于较晚的模型结果，排队期间取消会直接退出队列。"""
        task_id = self.store.create("安全边界", "", 100)["task_id"]
        run_id = self.store.enqueue(task_id)["run_id"]
        self.assertEqual(self.store.request_pause(task_id)["status"], "paused")
        self.assertIsNone(self.store.claim())
        self.store.enqueue(task_id)
        self.store.claim()
        self.assertEqual(self.store.request_pause(task_id)["status"], "pausing")
        self.assertEqual(self.store.finish(task_id, run_id, "completed")["status"], "paused")
        self.store.enqueue(task_id)
        self.store.claim()
        self.assertEqual(self.store.request_cancel(task_id)["status"], "cancelling")
        self.assertEqual(self.store.finish(task_id, run_id, "completed")["status"], "cancelled")
        queued_id = self.store.create("不消耗 Worker 位", "", 100)["task_id"]
        self.store.enqueue(queued_id)
        self.assertEqual(self.store.request_cancel(queued_id)["status"], "cancelled")
        self.assertIsNone(self.store.claim())

    def test_explicit_retry_reopens_exhausted_packet_without_replacing_run(self):
        """只在工作包耗尽后刷新模型尝试，同时保留任务和既有用量。"""
        task_id = self.store.create("修复无效结构化输出", "", 100)["task_id"]
        previous = self.store.enqueue(task_id)
        self.store.claim()
        self.store.update(task_id, usage={"calls": 7, "tokens": 310})
        self.store.finish(task_id, previous["run_id"], "review", error_type="MissingResult", error="结构化工作包无效")
        retried = self.store.enqueue(task_id, retry_limits={"max_revisions": 3, "max_tokens": 500000})
        self.assertEqual((retried["run_id"], retried["thread_id"]), (previous["run_id"], previous["thread_id"]))
        self.assertEqual(retried["usage"], {"calls": 7, "tokens": 310})
        self.assertTrue(retried["packet_generation"])
        self.store.claim()
        self.store.finish(task_id, previous["run_id"], "review", error_type="BudgetStop", error="预算耗尽")
        self.assertEqual(self.store.enqueue(task_id, retry_limits={"max_revisions": 3})["packet_generation"],
                         retried["packet_generation"])

    def test_pause_preserves_new_confirmation_requirement(self):
        """上一轮确认已经入队时，暂停后的新中断仍需要独立确认。"""
        task_id = self.store.create("分次复核", "", 100)["task_id"]
        run_id = self.store.enqueue(task_id)["run_id"]
        self.store.claim()
        self.store.finish(task_id, run_id, "waiting_human", interrupt={"document": "first"})
        self.store.enqueue(task_id, resume_input={"approval": "first"})
        self.store.claim()
        self.store.request_pause(task_id)
        paused = self.store.finish(task_id, run_id, "waiting_human", interrupt={"document": "second"})
        self.assertEqual(paused["interrupt"], {"document": "second"})
        self.assertIsNone(paused["resume_input"])
        with self.assertRaises(ValueError):
            self.store.enqueue(task_id)

    def test_legacy_task_database_is_independent(self):
        """在相同父目录使用新版存储也不会读写旧任务数据库。"""
        legacy = Store(self.store.root)
        old_task = legacy.create("旧任务", "", 100)
        new_task = self.store.create("新任务", "", 100)
        self.assertEqual([item["id"] for item in legacy.list_tasks()], [old_task["id"]])
        self.assertEqual([item["id"] for item in self.store.list_tasks()], [new_task["id"]])

    def test_abrupt_process_exit_recovers_original_run(self):
        """真实子进程在领取和写入检查点后异常退出，新 Worker 可取得锁并续领。"""
        task_id = self.store.create("进程异常恢复", "", 100)["task_id"]
        original = self.store.enqueue(task_id)
        crash_script = """
import os
import sys
from app.backend.agent.worker import WorkerFileLock
from app.backend.storage import V5Store, atomic_json

store = V5Store(sys.argv[1])
lock = WorkerFileLock(store.root / 'worker-v5.lock')
assert lock.acquire()
task = store.claim()
atomic_json(store.run_dir(task['task_id']) / 'checkpoint-test.json', {'stage': 'written'})
print('claimed', flush=True)
sys.stdin.readline()
os._exit(7)
"""
        with subprocess.Popen([sys.executable, "-B", "-c", crash_script, str(self.store.root)], text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
            competing_lock = WorkerFileLock(self.store.root / "worker-v5.lock")
            try:
                self.assertEqual(process.stdout.readline().strip(), "claimed")
                self.assertFalse(competing_lock.acquire())
                process.stdin.close()
                self.assertEqual(process.wait(timeout=5), 7)
                self.assertTrue(competing_lock.acquire())
                self.store.recover_interrupted()
                resumed = self.store.claim()
                self.assertEqual(resumed["run_id"], original["run_id"])
                self.assertEqual(resumed["attempt"], 2)
                self.assertEqual(read_json(self.store.run_dir(task_id) / "checkpoint-test.json"), {"stage": "written"})
                stale = self.store.finish(task_id, original["run_id"], "failed", attempt=1)
                self.assertEqual(stale["status"], "running")
                self.assertEqual(self.store.finish(task_id, original["run_id"], "completed", attempt=2)["status"], "completed")
                self.assertIn("recovered", {event["kind"] for event in self.store.events(task_id)})
            finally:
                if process.poll() is None:
                    process.kill()
                competing_lock.release()


class WorkerConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    """使用确定性回调验证调度并发和备用 Worker 接管。"""

    async def test_default_capacity_and_worker_takeover(self):
        """只运行两项；接管方恢复被关闭的尝试并完成其余队列工作。"""
        with tempfile.TemporaryDirectory() as folder:
            store = V5Store(folder)
            identifiers = [store.create(f"任务 {index}", "", 100)["task_id"] for index in range(3)]
            for task_id in identifiers:
                store.enqueue(task_id)
            entered: asyncio.Queue = asyncio.Queue()

            async def pending(task_id):
                """模拟尚未到达安全节点的第一次执行。"""
                await entered.put(task_id)
                await asyncio.Future()

            async def complete(task_id):
                """接管后用一个快速且可观测的回调完成队列。"""
                return "completed", {"stage": "checked"}

            primary = PersistentWorker(store, pending, poll_interval=0.025)
            standby = PersistentWorker(V5Store(folder), complete, poll_interval=0.025)
            try:
                self.assertTrue(await primary.start())
                self.assertFalse(await standby.start())
                for expected in identifiers[:2]:
                    self.assertEqual(await asyncio.wait_for(entered.get(), timeout=5), expected)
                self.assertEqual(store.get(identifiers[2])["status"], "queued")
                await primary.shutdown()
                async with asyncio.timeout(5):
                    while any(store.get(task_id)["status"] != "completed" for task_id in identifiers):
                        await asyncio.sleep(0.025)
                self.assertEqual([store.get(task_id)["attempt"] for task_id in identifiers], [2, 2, 1])
            finally:
                await primary.shutdown()
                await standby.shutdown()
