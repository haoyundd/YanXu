"""从本机持久队列领取图执行工作，并在进程退出后保留可恢复状态。"""

from __future__ import annotations

import asyncio
import errno
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import BinaryIO

from ..storage import V5Store


class WorkerFileLock:
    """同一数据目录只允许一个活跃 Worker。进程异常退出时由系统释放文件锁。"""

    def __init__(self, path: Path):
        """保留锁文件路径，直到实际竞争 Worker 身份才打开文件。"""
        self.path = path
        self.handle: BinaryIO | None = None

    def acquire(self) -> bool:
        """尝试非阻塞锁定，另一进程持锁时交回控制权。"""
        if self.handle is not None:
            return True
        handle = self.path.open("a+b")
        try:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            handle.close()
            if error.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                return False
            raise
        self.handle = handle
        return True

    def release(self) -> None:
        """关闭持锁句柄。保留锁文件，确保后续进程竞争同一个文件。"""
        if self.handle is not None:
            self.handle.close()
            self.handle = None


class PersistentWorker:
    """以固定并发数运行科研任务，图执行和业务验收由注入的回调负责。"""

    def __init__(self, store: V5Store, execute: Callable[[str], Awaitable[tuple[str, dict]]],
                 concurrency: int = 2, poll_interval: float = 0.2):
        """绑定队列和执行回调。一个领取任务对应一次有界的执行尝试。"""
        if concurrency < 1 or poll_interval <= 0:
            raise ValueError("Worker 并发数与轮询间隔必须大于零")
        self.store = store
        self.execute = execute
        self.concurrency = concurrency
        self.poll_interval = poll_interval
        self._lock = WorkerFileLock(store.root / "worker-v5.lock")
        self._dispatch: asyncio.Task | None = None
        self._wake_event = asyncio.Event()
        self._jobs: set[asyncio.Task] = set()

    def _acquire(self) -> bool:
        """只在首次取得互斥锁时恢复中断记录，避免看守进程重排其他 Worker 的工作。"""
        if self._lock.handle is not None:
            return True
        if self.store.accounts is not None and not self.store.accounts.initialized():
            # 首次绑定与旧队列处理在一个事务中完成，之前不恢复任何中断运行。
            return False
        if not self._lock.acquire():
            return False
        try:
            self.store.recover_interrupted()
        except BaseException:
            self._lock.release()
            raise
        return True

    async def start(self) -> bool:
        """启动调度。已有 Worker 时进入等待，并在锁释放后自动接管。"""
        if self._dispatch is not None:
            return self._lock.handle is not None
        self._wake_event = asyncio.Event()
        active = self._acquire()
        self._dispatch = asyncio.create_task(self._serve(), name="research-v5-worker")
        return active

    async def shutdown(self) -> None:
        """停止领取并等待进程内执行退出，未结束的任务交给下次持锁 Worker 恢复。"""
        if self._dispatch is None:
            return
        self._dispatch.cancel()
        try:
            await self._dispatch
        except asyncio.CancelledError:
            pass
        finally:
            # 调度协程尚未获得执行机会就被取消时，也需要释放 start 已取得的锁。
            self._lock.release()
            self._dispatch = None

    def wake(self) -> None:
        """本进程提交新任务后唤醒调度器，其他进程的提交由 SQLite 轮询发现。"""
        self._wake_event.set()

    async def _serve(self) -> None:
        """持锁后按可用并发数领取，空闲时等待入队、完成信号或轮询超时。"""
        try:
            while True:
                if self._acquire():
                    while len(self._jobs) < self.concurrency:
                        task = self.store.claim()
                        if task is None:
                            break
                        job = asyncio.create_task(self._run(task), name="research-v5:" + task["task_id"])
                        self._jobs.add(job)
                        job.add_done_callback(self._job_done)
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=self.poll_interval)
                except TimeoutError:
                    pass
                self._wake_event.clear()
        finally:
            # 先等待任务退出，防止同一数据目录的新 Worker 提前开始恢复。
            jobs = list(self._jobs)
            for job in jobs:
                job.cancel()
            try:
                await asyncio.gather(*jobs, return_exceptions=True)
            finally:
                self._lock.release()

    def _job_done(self, job: asyncio.Task) -> None:
        """释放并发位；数据库等非业务故障仍由事件循环记录完整错误。"""
        self._jobs.discard(job)
        self.wake()
        if not job.cancelled() and job.exception() is not None:
            asyncio.get_running_loop().call_exception_handler({
                "message": "Worker 未能持久登记执行状态", "exception": job.exception(), "task": job,
            })

    async def _run(self, task: dict) -> None:
        """执行回调并登记结果。发生故障时保留检查点与可重试状态。"""
        task_id, run_id, attempt = task["task_id"], task["run_id"], task["attempt"]
        try:
            if self.store.get(task_id)["status"] == "running":
                status, details = await self.execute(task_id)
            else:
                status, details = "paused", {}
            self.store.finish(task_id, run_id, status, attempt=attempt, **details)
        except Exception as error:
            # 公共任务状态仅记录异常类型，避免泄露模型请求或材料原文。
            self.store.finish(task_id, run_id, "failed", attempt=attempt,
                              error="任务执行异常，可以从检查点重试", error_type=type(error).__name__)
