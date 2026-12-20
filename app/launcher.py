"""Windows 可执行入口：启动本机服务并打开工作台。"""

from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def open_when_ready(url: str, port: int) -> None:
    """等待本机端口准备完毕后打开页面，不用固定长时间睡眠。"""
    for _ in range(60):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                webbrowser.open(url)
                return
        except OSError:
            time.sleep(0.25)


def main() -> None:
    """固定只监听回环地址；端口已占用时验证是否为同一应用。"""
    if sys.argv[1:2] == ["--research-preflight"]:
        # 冻结与源码模式走同一个内置科研预检，不再启动科研 CLI。
        import json
        from app.backend.research import preflight
        print(json.dumps(preflight(), ensure_ascii=False))
        return
    parser = argparse.ArgumentParser(description="研序科研综述工作台")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    url = f"http://127.0.0.1:{args.port}"
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", args.port))
    except OSError:
        from urllib.request import urlopen
        import json
        try:
            with urlopen(url + "/api/health", timeout=2) as response:
                data = json.load(response)
            if (data.get("status") == "ok" and data.get("application") == "research-console"
                    and data.get("research_engine") == "native"):
                # 旧版也使用内置科研核心，只有提供同一工作台协议时才能复用该服务。
                if data.get("workspace_version") != 2:
                    raise SystemExit(f"端口 {args.port} 正在运行旧版研序，请先结束旧版，或通过 --port 指定其他端口。")
                if not args.no_browser:
                    webbrowser.open(url)
                return
        except Exception:
            pass
        raise SystemExit(f"端口 {args.port} 已被其他程序使用，请关闭占用程序后重试。")
    import uvicorn
    from app.backend.main import create_app
    if not args.no_browser:
        threading.Thread(target=open_when_ready, args=(url, args.port), daemon=True).start()
    # 不记录查询参数和上传路径；生产界面通过构建后的静态资源提供。
    uvicorn.run(create_app(), host="127.0.0.1", port=args.port, access_log=False, log_level="warning")


if __name__ == "__main__":
    main()
