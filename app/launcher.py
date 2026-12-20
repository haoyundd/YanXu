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


def maintain(action: str) -> None:
    """维护操作只在本机交互式终端执行。敏感输入不进入命令行参数或重定向日志。"""
    from getpass import getpass
    from app.backend.accounts import Accounts, backup_before_upgrade
    from app.backend.storage import V5Store

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SystemExit("请在本机交互式终端中执行此操作，不能重定向输入或输出。")
    root = V5Store.data_root()
    backup_before_upgrade(root)
    store = V5Store(root)
    accounts = Accounts(store)
    try:
        if action == "setup":
            print("首次设置码（15 分钟内有效，仅可使用一次）", accounts.issue_setup())
        elif action == "key":
            key = getpass("平台 DeepSeek API Key（输入时不显示） ").strip()
            if not key:
                raise ValueError("未提供密钥，保留原配置")
            store.save_settings({"api_key": key})
            print("本机平台密钥已更新。")
        elif action == "repair":
            print("补建管理员将停用旧管理员，不改变研究资料归属。")
            name = input("请输入新管理员账号，留空取消 ").strip()
            if not name:
                return
            password = getpass("新密码（至少 15 个字符） ")
            if password != getpass("再次输入新密码 "):
                raise ValueError("两次密码不一致，操作已取消")
            print("管理员恢复码，请离线保存", accounts.replace_admin(name, password))
    except ValueError as error:
        raise SystemExit(str(error)) from None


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
    local = parser.add_mutually_exclusive_group()
    local.add_argument("--setup-code", action="store_const", const="setup", dest="maintenance",
                       help="在本机生成一次性的首次设置码")
    local.add_argument("--repair-admin", action="store_const", const="repair", dest="maintenance",
                       help="管理员凭据全部丢失时补建管理账号")
    local.add_argument("--configure-key", action="store_const", const="key", dest="maintenance",
                       help="通过本机终端配置平台模型凭据")
    args = parser.parse_args()
    if args.maintenance:
        maintain(args.maintenance)
        return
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
                if data.get("workspace_version") != 2 or data.get("auth_version") != 1:
                    raise SystemExit(f"端口 {args.port} 正在运行旧版研序，请先结束旧版，或通过 --port 指定其他端口。")
                if not args.no_browser:
                    webbrowser.open(url)
                return
        except Exception:
            pass
        raise SystemExit(f"端口 {args.port} 已被其他程序使用，请关闭占用程序后重试。")
    import uvicorn
    from app.backend.main import create_app
    application = create_app()
    if not application.state.accounts.initialized() and sys.stdout.isatty():
        print("首次设置码（15 分钟有效）", application.state.accounts.issue_setup(), flush=True)
    if not args.no_browser:
        threading.Thread(target=open_when_ready, args=(url, args.port), daemon=True).start()
    # 不记录查询参数和上传路径；生产界面通过构建后的静态资源提供。
    uvicorn.run(application, host="127.0.0.1", port=args.port, access_log=False, log_level="warning")


if __name__ == "__main__":
    main()
