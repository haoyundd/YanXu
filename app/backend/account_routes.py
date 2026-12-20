"""登录、首次设置和管理员接口。所有请求在读取研究文件前通过统一访问校验。"""
from __future__ import annotations

import hmac
import secrets
from dataclasses import asdict

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from .accounts import AccessError, Accounts, SESSION_SECONDS, digest


class Fields(BaseModel):
    """拒绝额外的角色、归属、可用额度等客户端字段。"""
    model_config = ConfigDict(extra="forbid", strict=True, str_max_length=256, hide_input_in_errors=True)


class Login(Fields):
    name: str
    password: str = Field(repr=False)


class Redeem(Login):
    code: str = Field(repr=False)


class Setup(Fields):
    code: str = Field(repr=False)
    admin: str
    admin_password: str = Field(repr=False)
    personal: str
    personal_password: str = Field(repr=False)
    quota: int = Field(ge=0, le=10_000_000_000)


class PasswordChange(Fields):
    current: str = Field(repr=False)
    new: str | None = Field(default=None, repr=False)


class Invitation(Fields):
    name: str


class Grant(Fields):
    amount: int = Field(gt=0, le=10_000_000_000)
    operation: str = Field(pattern=r"^[0-9a-f]{32}$")


class StateChange(Fields):
    enabled: bool


class Budget(Fields):
    max_tokens: int = Field(gt=0, le=10**15)


def _cookie(request: Request, *, temporary=False) -> str:
    """按本机实例区分会话，隔离临时测试目录和正式工作台。"""
    key = request.app.state.cookie_key
    return ("yx_init_" if temporary else "yx_session_") + key


def _set_cookie(response: Response, request: Request, token: str, *, temporary=False) -> None:
    """浏览器只携带不透明随机值，页面脚本不接触会话凭证。"""
    response.set_cookie(_cookie(request, temporary=temporary), token, httponly=True, samesite="strict",
                        path=request.app.state.api_path, secure=request.url.scheme == "https",
                        max_age=1800 if temporary else SESSION_SECONDS)


def _csrf(secret: str) -> str:
    """将写请求令牌绑定到当前会话或首次登录页面的一次随机挑战。"""
    return digest("yanxu-csrf:" + secret)


_PUBLIC_POSTS = {"/api/auth/" + name for name in ("setup", "login", "activate", "recover")}


def authorize(request: Request) -> None:
    """按实际路由的任务编号与来源验证权限。未知业务地址不继承匿名访问权。"""
    path = request.scope["path"].rstrip("/") or "/"
    if not path.startswith("/api/"):
        return
    if request.method == "GET" and path in {"/api/health", "/api/auth/session"}:
        return
    accounts: Accounts = request.app.state.accounts
    public = request.method == "POST" and path in _PUBLIC_POSTS
    secret = request.cookies.get(_cookie(request), "")
    who = accounts.identify(secret)
    if not public and not who:
        raise AccessError(401, "登录已失效，请重新登录")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        key = secret if who else request.cookies.get(_cookie(request, temporary=True), "")
        supplied = request.headers.get("x-yanxu-csrf", "")
        if not key or not hmac.compare_digest(_csrf(key).encode(), supplied.encode()):
            raise AccessError(403, "页面验证已过期，请刷新后重试")
    if public:
        return
    request.state.who = who
    request.state.session = secret
    if path.startswith("/api/auth/"):
        return
    if path.startswith("/api/admin/"):
        if who.role != "admin":
            raise AccessError(403, "需要管理员权限")
        return
    if path == "/api/settings" and request.method == "GET":
        return
    if path.startswith("/api/settings"):
        raise AccessError(403, "平台配置由本机维护者管理")
    parts = path.split("/")
    if len(parts) >= 4 and parts[2] in {"tasks", "workspace"}:
        tid = parts[3]
        source = accounts.source(who, tid)
        if not source:
            raise AccessError(404, "任务不存在")
        try:
            entry = request.app.state.workspace.catalog.entry(tid)
        except (KeyError, ValueError):
            raise AccessError(404, "任务不存在") from None
        if entry.source_key != source:
            raise AccessError(404, "任务不存在")
    if who.role != "researcher":
        raise AccessError(403, "请使用个人研究账号访问工作台")


def session_valid(request: Request) -> bool:
    """持续推送在注销、过期、停用或换号后停止，不能只校验建连时刻。"""
    accounts = getattr(request.app.state, "accounts", None)
    return not accounts or accounts.identify(request.state.session) == request.state.who


def account_router(accounts: Accounts, catalog) -> APIRouter:
    """按用途划分会话、管理和研究预算接口，管理端只拿到汇总数据。"""
    router = APIRouter(prefix="/api")

    def profile(who, token):
        quota = accounts.quota.snapshot(who.id) if who and who.role == "researcher" else None
        return {"user": asdict(who) if who else None, "initialized": accounts.initialized(),
                "csrf": _csrf(token), "quota": quota}

    @router.get("/auth/session")
    def session(request: Request, response: Response):
        """登录前只返回是否已完成设置及防伪令牌，不返回历史信息。"""
        token = request.cookies.get(_cookie(request), "")
        who = accounts.identify(token)
        if not who:
            token = request.cookies.get(_cookie(request, temporary=True))
            if not token or len(token) != 43:
                token = secrets.token_urlsafe(32)
            _set_cookie(response, request, token, temporary=True)
        return profile(who, token)

    def check(request, action, name):
        """登录尝试以账号和直连来源分别计数，不信任客户端代理头。"""
        accounts.throttle(action, name, request.client.host if request.client else "local")

    @router.post("/auth/setup")
    def setup(data: Setup, request: Request):
        """首次设置只可完成一次。成功后分开交付两份恢复码。"""
        check(request, "setup", "local")
        return accounts.setup(**data.model_dump(), catalog=catalog)

    @router.post("/auth/login")
    def login(data: Login, request: Request, response: Response):
        """登录成功后换用全新的服务端会话。"""
        check(request, "login", data.name)
        who, secret = accounts.login(data.name, data.password)
        accounts.logout(request.cookies.get(_cookie(request), ""))
        response.delete_cookie(_cookie(request, temporary=True), path=request.app.state.api_path)
        _set_cookie(response, request, secret)
        return profile(who, secret)

    @router.post("/auth/logout")
    def logout(request: Request, response: Response):
        """清除当前会话，不改变独立运行的研究任务。"""
        accounts.logout(request.state.session)
        response.delete_cookie(_cookie(request), path=request.app.state.api_path)
        return {"ok": True}

    @router.post("/auth/activate")
    @router.post("/auth/recover")
    def redeem(data: Redeem, request: Request):
        """激活或重置成功后只返回一次新的恢复码。"""
        activate = request.scope["path"].endswith("/activate")
        check(request, "activate" if activate else "recover", data.name)
        recovery = accounts.redeem(data.name, data.code, data.password, activate=activate)
        return {"recovery": recovery}

    @router.post("/auth/password")
    def change(data: PasswordChange, request: Request, response: Response):
        """验证原密码后换领恢复码，修改密码时撤销全部登录。"""
        who = request.state.who
        check(request, "password", who.id)
        code = accounts.change(who, data.current, data.new)
        if data.new is not None:
            response.delete_cookie(_cookie(request), path=request.app.state.api_path)
        return {"recovery": code, "login_required": data.new is not None}

    @router.get("/admin/users")
    def members():
        """账号列表不返回研究标题、任务编号或对话内容。"""
        return {"users": accounts.quota.members()}

    @router.post("/admin/users")
    def invite(data: Invitation, request: Request):
        """为新用户生成限时激活码，管理员无需设置对方密码。"""
        return accounts.invite(request.state.who, data.name)

    @router.post("/admin/users/{uid}/activation")
    def reissue(uid: str, request: Request):
        return accounts.reissue(request.state.who, uid)

    @router.put("/admin/users/{uid}/status")
    def status(uid: str, data: StateChange, request: Request):
        accounts.enable(request.state.who, uid, data.enabled)
        return {"enabled": data.enabled}

    @router.post("/admin/users/{uid}/grants")
    def grant(uid: str, data: Grant, request: Request):
        return accounts.quota.grant(request.state.who, uid, data.amount, data.operation)

    @router.put("/tasks/{tid}/budget")
    def adjust(tid: str, data: Budget, request: Request):
        """修改单项上限不会自动启动任务。"""
        return accounts.quota.adjust(tid, request.state.who.id, data.max_tokens)

    return router
