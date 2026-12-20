"""DeepSeek 官方接口适配：保留工具协议、限制重试并隔离敏感错误。"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
import re
from typing import Any

import httpx


OFFICIAL_BASE_URL = "https://api.deepseek.com"
_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_TIMEOUT = httpx.Timeout(connect=15.0, read=180.0, write=30.0, pool=15.0)


class ModelError(Exception):
    """向应用层提供安全错误，不携带密钥、响应正文或 HTTP 请求。"""

    def __init__(self, message: str, *, retryable: bool = False,
                 code: str = "model_error", status_code: int | None = None):
        """保存可显示的固定错误信息和供执行器决策的分类字段。"""
        super().__init__(message)
        self.retryable = retryable
        self.code = code
        self.status_code = status_code


def _validate_calls(calls: Any) -> None:
    """校验工具调用的基本协议和 JSON 参数，拒绝不完整的执行指令。"""
    if not isinstance(calls, list) or not calls:
        raise ValueError("工具调用必须是非空列表")
    ids: set[str] = set()
    for call in calls:
        if not isinstance(call, dict) or call.get("type") != "function":
            raise ValueError("工具调用类型必须为 function")
        call_id = call.get("id")
        function = call.get("function")
        if not isinstance(call_id, str) or not call_id or call_id in ids:
            raise ValueError("工具调用编号缺失或重复")
        ids.add(call_id)
        if not isinstance(function, dict) or not isinstance(function.get("name"), str):
            raise ValueError("工具调用缺少函数名称")
        if not _NAME.fullmatch(function["name"]):
            raise ValueError("工具函数名称格式无效")
        arguments = function.get("arguments")
        if not isinstance(arguments, str):
            raise ValueError("工具参数必须是 JSON 字符串")
        try:
            parsed = json.loads(arguments)
        except (ValueError, TypeError):
            raise ValueError("工具参数不是有效 JSON") from None
        if not isinstance(parsed, dict):
            raise ValueError("工具参数必须是 JSON 对象")


def _validate_input(messages: Any, tools: Any, max_tokens: Any) -> None:
    """在发起网络请求前校验文本消息、工具定义和生成预算。"""
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages 必须是非空列表")
    if type(max_tokens) is not int or not 1 <= max_tokens <= 131072:
        raise ValueError("max_tokens 必须为 1 到 131072 的整数")
    for message in messages:
        if not isinstance(message, dict):
            raise ValueError("消息必须是对象")
        role = message.get("role")
        if role not in {"system", "user", "assistant", "tool"}:
            raise ValueError("消息角色无效")
        content = message.get("content")
        if not isinstance(content, str) and not (role == "assistant" and content is None):
            raise ValueError("消息正文必须为字符串，工具调用消息可以为空")
        if role == "tool" and not isinstance(message.get("tool_call_id"), str):
            raise ValueError("工具结果缺少 tool_call_id")
        if role == "assistant":
            reasoning = message.get("reasoning_content")
            if reasoning is not None and not isinstance(reasoning, str):
                raise ValueError("reasoning_content 必须是字符串")
            if message.get("tool_calls") is not None:
                _validate_calls(message["tool_calls"])
    if tools is not None:
        if not isinstance(tools, list):
            raise ValueError("tools 必须为列表")
        names: set[str] = set()
        for tool in tools:
            if not isinstance(tool, dict) or tool.get("type") != "function":
                raise ValueError("工具定义类型必须为 function")
            function = tool.get("function")
            if not isinstance(function, dict):
                raise ValueError("工具定义缺少 function")
            name = function.get("name")
            if not isinstance(name, str) or not _NAME.fullmatch(name) or name in names:
                raise ValueError("工具名称格式无效或重复")
            names.add(name)
            parameters = function.get("parameters")
            if not isinstance(parameters, dict) or parameters.get("type") != "object":
                raise ValueError("工具参数定义必须为 object JSON Schema")
            if not isinstance(parameters.get("properties", {}), dict):
                raise ValueError("工具 properties 必须为对象")
    try:
        # 禁止 NaN、不可序列化对象在 HTTP 客户端内部产生含用户数据的异常。
        json.dumps({"messages": messages, "tools": tools}, allow_nan=False)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("消息或工具定义无法序列化为 JSON") from None


def _retry_delay(retry_after: str | None, attempt: int) -> float:
    """解析 Retry-After 秒数或 HTTP 日期，等待最多 30 秒且支持取消。"""
    delay = float(2 ** attempt)
    if retry_after:
        try:
            candidate = float(retry_after)
        except ValueError:
            try:
                target = parsedate_to_datetime(retry_after)
                if target.tzinfo is None:
                    target = target.replace(tzinfo=timezone.utc)
                candidate = (target - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                candidate = delay
        if math.isfinite(candidate):
            delay = max(delay, candidate)
    return min(30.0, max(0.0, delay))


class DeepSeekClient:
    """仅向官方固定域名发送密钥的可取消异步模型客户端。"""

    def __init__(self, api_key: str, model: str = "deepseek-flash",
                 base_url: str = OFFICIAL_BASE_URL, *, client: httpx.AsyncClient | None = None):
        """凭据仅驻留内存；注入的 HTTP 客户端由调用者负责关闭。"""
        if (not isinstance(api_key, str) or not api_key
                or any(not 33 <= ord(char) <= 126 for char in api_key)):
            # HTTP 认证头仅接受可打印 ASCII，避免底层编码异常携带凭据片段。
            raise ValueError("请提供非空且格式有效的 API Key")
        if not isinstance(model, str) or not _NAME.fullmatch(model):
            raise ValueError("模型名称格式无效")
        if base_url != OFFICIAL_BASE_URL:
            raise ValueError("仅允许使用 DeepSeek 官方 HTTPS 地址")
        self._api_key = api_key
        self.model = model
        self._owns_client = client is None
        # 不继承系统代理且不跟随重定向，避免认证头经意外代理或跳转发送到其他地址。
        self._client = client or httpx.AsyncClient(timeout=_TIMEOUT, trust_env=False,
                                                  follow_redirects=False)

    async def aclose(self) -> None:
        """关闭自行创建的连接池，不关闭外部注入的共享客户端。"""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> DeepSeekClient:
        """支持 async with，便于调用者可靠释放连接。"""
        return self

    async def __aexit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        """即使任务失败，也释放本适配器持有的连接池。"""
        await self.aclose()

    async def complete(self, messages: list, tools: list | None = None,
                       max_tokens: int = 8192) -> dict:
        """启用思考模式完成一次模型调用，完整保留 assistant 协议字段。"""
        return await self._complete(messages, tools, max_tokens, thinking=True)

    async def test_connection(self) -> dict:
        """使用关闭思考的短请求验证凭据和模型，返回与 complete 相同的结构。"""
        return await self._complete([{"role": "user", "content": "Reply OK."}],
                                    None, 32, thinking=False)

    async def _complete(self, messages: list, tools: list | None,
                        max_tokens: int, *, thinking: bool) -> dict:
        """构造原生 HTTP JSON；extra_body 中的字段在此直接放入请求顶层。"""
        _validate_input(messages, tools, max_tokens)
        payload = {"model": self.model, "messages": copy.deepcopy(messages),
                   "max_tokens": max_tokens, "stream": False,
                   "thinking": {"type": "enabled" if thinking else "disabled"}}
        if thinking:
            payload["reasoning_effort"] = "high"
        if tools:
            payload["tools"] = copy.deepcopy(tools)
        for attempt in range(3):
            try:
                response = await self._client.post(
                    OFFICIAL_BASE_URL + "/chat/completions", json=payload,
                    headers={"Authorization": "Bearer " + self._api_key,
                             "Content-Type": "application/json"},
                    timeout=_TIMEOUT, follow_redirects=False)
            except httpx.TimeoutException:
                # 网络超时可能已经产生计费，留给执行器决定是否重试。
                raise ModelError("模型请求超时，请稍后重试。", retryable=True,
                                 code="timeout") from None
            except httpx.RequestError:
                raise ModelError("无法连接模型服务，请检查网络。", retryable=True,
                                 code="connection_error") from None
            status = response.status_code
            # 只对限流和服务端暂时故障做有限自动重试；鉴权或参数错误应立即交给用户修正。
            if status == 429 or 500 <= status <= 599:
                delay = _retry_delay(response.headers.get("retry-after"), attempt)
                await response.aclose()
                if attempt < 2:
                    await asyncio.sleep(delay)
                    continue
                raise ModelError("模型服务繁忙，已达到重试上限。", retryable=True,
                                 code="rate_limited" if status == 429 else "service_error",
                                 status_code=status) from None
            if not 200 <= status <= 299:
                await response.aclose()
                if status in {401, 403}:
                    raise ModelError("模型身份验证失败，请检查 API Key 和访问权限。",
                                     code="authentication_error", status_code=status) from None
                raise ModelError("模型服务拒绝了请求，请检查模型与参数设置。",
                                 code="request_rejected", status_code=status) from None
            try:
                body = response.json()
            except (ValueError, UnicodeError):
                raise ModelError("模型返回的内容不是有效 JSON。", code="invalid_response",
                                 retryable=True) from None
            finally:
                await response.aclose()
            return self._parse_response(body, response.headers.get("x-request-id"))
        raise ModelError("模型请求未完成。", retryable=True)  # 防御性分支。

    def _parse_response(self, body: Any, request_id: str | None) -> dict:
        """严格区分空输出、截断和错误工具参数，禁止将无效结果登记为成功。"""
        invalid = ModelError("模型响应结构无效，请重试。", retryable=True,
                             code="invalid_response")
        if not isinstance(body, dict) or not isinstance(body.get("choices"), list) or not body["choices"]:
            raise invalid
        choice = body["choices"][0]
        if not isinstance(choice, dict):
            raise invalid
        # 截断输出即使包含可解析片段也不能作为完整科研提交，否则可能缺失引文或审阅条件。
        if choice.get("finish_reason") == "length":
            raise ModelError("模型输出达到长度上限，请缩小任务或提高生成预算。",
                             code="truncated_output", retryable=True)
        if choice.get("finish_reason") in {"content_filter", "insufficient_system_resource"}:
            raise ModelError("模型未能完成本次生成。", code="incomplete_output", retryable=True)
        message = choice.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise invalid
        content = message.get("content")
        if content is not None and not isinstance(content, str):
            raise invalid
        if message.get("reasoning_content") is not None and not isinstance(message["reasoning_content"], str):
            raise invalid
        calls = message.get("tool_calls")
        if calls:
            try:
                _validate_calls(calls)
            except ValueError:
                raise ModelError("模型返回的工具调用无效，请重试。",
                                 code="invalid_tool_call", retryable=True) from None
        elif calls is not None and not isinstance(calls, list):
            raise invalid
        if not calls and not (isinstance(content, str) and content.strip()):
            raise ModelError("模型返回空内容，请重试。", code="empty_response", retryable=True)
        if choice.get("finish_reason") == "tool_calls" and not calls:
            raise invalid
        usage = body.get("usage", {})
        if not isinstance(usage, dict):
            raise invalid
        clean_usage = {}
        for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = usage.get(field, 0)
            if type(value) is not int or value < 0:
                raise invalid
            clean_usage[field] = value
        if "total_tokens" not in usage:
            clean_usage["total_tokens"] = clean_usage["prompt_tokens"] + clean_usage["completion_tokens"]
        # 原样保留工具调用及 reasoning_content，下一轮协议需要它们；界面日志由执行器另行脱敏。
        result = {"message": copy.deepcopy(message), "usage": clean_usage}
        candidate = request_id or body.get("id")
        if isinstance(candidate, str) and _REQUEST_ID.fullmatch(candidate) and self._api_key not in candidate:
            result["request_id"] = candidate
        return result
