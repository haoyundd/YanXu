"""Linux 容器入口。仅装载已设置账号并核验过归属的独立数据卷。"""
from __future__ import annotations

import json
import os
import re
import sys
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit


PORT = 8768
LOOPBACK = f"http://127.0.0.1:{PORT}"


def origin() -> str:
    """仅接受固定的回环入口，或由本机反向代理终止 TLS 的单个 HTTPS 站点。"""
    value = os.environ.get("YANXU_ORIGIN", LOOPBACK)
    if value == LOOPBACK:
        return value
    host = urlsplit(value).hostname or ""
    if (value != "https://" + host or len(host) > 253 or "." not in host or
            any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                for part in host.split("."))):
        raise ValueError("YANXU_ORIGIN 须为完整的 HTTPS 域名，不含路径或端口")
    return value


def healthy() -> bool:
    """容器内探活沿用对外 Host，不开放额外的管理端口或免登录业务接口。"""
    conn = HTTPConnection("127.0.0.1", PORT, timeout=5)
    try:
        conn.request("GET", "/api/health", headers={"Host": urlsplit(origin()).netloc})
        response = conn.getresponse()
        return response.status == 200 and json.load(response).get("auth_version") == 1
    finally:
        conn.close()


def application(root: Path):
    """挂载错误或归属异常时拒绝启动，防止新建空库和重新认领历史任务。"""
    from .backend.archives import read_database
    from .backend.main import create_app

    db_path = root / "tasks-v5.sqlite3"
    if not db_path.is_file() or db_path.is_symlink():
        raise RuntimeError("未挂载研序账号库")
    with read_database(db_path, archived=False) as db:
        if not db.execute("SELECT 1 FROM account_meta WHERE personal_id IS NOT NULL").fetchone():
            raise RuntimeError("请先在本机完成首次设置，再导入服务器")
        owners = dict(db.execute("SELECT task_id,source FROM task_owners WHERE source<>'live'"))
    app = create_app(root, worker_concurrency=1, server_origin=origin(), url_prefix="/yanxu")
    actual = app.state.workspace.catalog.archive_sources(refresh=True)
    if any(actual.get(tid) != source or source == "conflict" for tid, source in owners.items()):
        raise RuntimeError("历史档案缺失或归属不一致，请核对迁移数据卷")
    return app


def serve() -> None:
    """单进程运行队列和 API，平台密钥仅从只读挂载文件装入运行时。"""
    import uvicorn

    os.umask(0o077)
    key = Path("/run/secrets/deepseek")
    if key.is_file():
        os.environ["DEEPSEEK_API_KEY"] = key.read_text(encoding="utf-8").strip()
    uvicorn.run(application(Path("/data")), host="0.0.0.0", port=PORT,
                access_log=False, proxy_headers=False, server_header=False,
                timeout_graceful_shutdown=60)


if __name__ == "__main__":
    if sys.argv[1:] == ["--health"]:
        sys.exit(0 if healthy() else 1)
    serve()
