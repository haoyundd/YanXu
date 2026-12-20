"""离线测试通过正式接口完成设置和登录。每次测试进程只生成一次临时密码。"""
from __future__ import annotations

from secrets import token_urlsafe

PERSONAL = "researcher"
ADMIN = "manager"
PERSONAL_PASSWORD = token_urlsafe(26)
ADMIN_PASSWORD = token_urlsafe(26)


def session(client) -> dict:
    """像浏览器一样获取与当前 Cookie 绑定的防伪令牌。"""
    result = client.get("/api/auth/session").raise_for_status().json()
    client.headers["X-Yanxu-CSRF"] = result["csrf"]
    return result


def bootstrap(client, quota: int = 3_000_000) -> dict:
    """只初始化临时数据目录，重复打开已有测试库不能再次发放额度。"""
    if session(client)["initialized"]:
        return {}
    code = client.app.state.accounts.issue_setup()
    return client.post("/api/auth/setup", json={
        "code": code, "admin": ADMIN, "admin_password": ADMIN_PASSWORD,
        "personal": PERSONAL, "personal_password": PERSONAL_PASSWORD, "quota": quota,
    }).raise_for_status().json()


def login(client, name: str = PERSONAL, password: str = PERSONAL_PASSWORD) -> dict:
    """走真实密码验证和服务端会话签发，后续请求沿用新令牌。"""
    session(client)
    data = client.post("/api/auth/login", json={"name": name, "password": password}).raise_for_status().json()
    client.headers["X-Yanxu-CSRF"] = data["csrf"]
    return data


def signed_in(client, quota: int = 3_000_000) -> dict:
    """原有科研和工作台用例以个人账号运行，保留真实权限及计费路径。"""
    bootstrap(client, quota)
    return login(client)
