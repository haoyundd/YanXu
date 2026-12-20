"""以合成材料和脚本模型运行真实浏览器回归。不会读取本机账号库或调用付费模型。"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

from docx import Document
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.backend import main
from test_app_research_v5 import ScriptedResearchModel, SOURCE_TEXT, REPORT_TEXT
from test_v2_chat import StreamModel


def verify():
    """隔离数据库、端口和测试账号。子进程只从临时环境读取一次性设置码。"""
    os.environ.pop("DEEPSEEK_API_KEY", None)
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    output = Path(os.environ.get("YANXU_BROWSER_OUTPUT", ROOT / "outputs" / "accounts-browser"))
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp, socket.socket() as listener:
        root = Path(temp)
        override = os.environ.get("YANXU_TEST_DIST")
        if override:
            shutil.copytree(override, root / "app/frontend/dist")
            main.PROJECT_ROOT = root
        assert (main.PROJECT_ROOT / "app/frontend/dist/index.html").is_file()
        material = Document()
        material.add_paragraph(SOURCE_TEXT)
        material.save(root / "sample.docx")

        class ControlledResearchModel(ScriptedResearchModel):
            """让首次调用停在确定的执行位置，便于浏览器验证退出和事件流关闭。"""
            def _generate(self, messages, stop=None, run_manager=None, **kwargs):
                if not (root / "continue").exists():
                    (root / "model-started").touch()
                    until = time.monotonic() + 40
                    while not (root / "continue").exists():
                        if time.monotonic() > until:
                            raise TimeoutError("浏览器未完成退出检查")
                        time.sleep(.05)
                else:
                    (root / "next-call").touch()
                return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

        def scripted(key, settings):
            """只取本次合成任务的原件定位，所有业务约束仍由正式执行器检查。"""
            assert not key
            task = next(t for t in app.state.store.list_tasks() if t["status"] == "running")
            source = app.state.bridge.corpus(task["id"])["sources"][0]
            return ControlledResearchModel(source_id=source["source_id"], evidence_id=source["blocks"][0]["block_id"])

        app = main.create_app(root / "runtime", model_factory=scripted, chat_model_factory=lambda *_: StreamModel())
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            end = time.monotonic() + 60
            while not server.started and time.monotonic() < end and thread.is_alive():
                time.sleep(.1)
            if not server.started:
                raise RuntimeError("临时服务未启动")
            env = {**os.environ, "YX_BASE": f"http://127.0.0.1:{port}", "YX_DIR": temp,
                   "YX_SETUP": app.state.accounts.issue_setup(), "YX_OUT": str(output)}
            subprocess.run(["node", str(ROOT / "tests/account_browser.cjs")], check=True, env=env, timeout=240)
            for name in ("download.docx", "mobile.docx"):
                word = Document(root / name)
                assert REPORT_TEXT[:15] in "".join(p.text for p in word.paragraphs)
            print("两位研究者的 Word 下载均已回读，正文与合成报告一致")
        finally:
            (root / "continue").touch()
            server.should_exit = True
            thread.join(timeout=20)
            if thread.is_alive():
                raise RuntimeError("临时服务未正常退出")


if __name__ == "__main__":
    verify()
