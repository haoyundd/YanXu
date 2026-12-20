"""使用离线 HTTP 传输验证模型协议、失败隔离和可取消性。"""

import asyncio
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.backend.agent.deepseek import DeepSeekClient, ModelError, _retry_delay


def completion(message=None, *, finish_reason="stop"):
    """构造不含真实凭据的官方协议响应。"""
    return {"id": "chatcmpl-test", "choices": [{"finish_reason": finish_reason,
            "message": message or {"role": "assistant", "content": "OK"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}


class DeepSeekClientTests(unittest.IsolatedAsyncioTestCase):
    """确保所有 API 测试只进入 MockTransport，不发出真实网络请求。"""

    async def asyncSetUp(self):
        """集中登记客户端以便每个测试后关闭测试连接池。"""
        self.clients = []

    async def asyncTearDown(self):
        """释放测试创建的所有 HTTP 客户端。"""
        for client in self.clients:
            await client.aclose()

    def adapter(self, handler):
        """注入离线传输并使用明确的虚构测试密钥。"""
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.clients.append(client)
        return DeepSeekClient("test-placeholder-token", client=client)

    async def test_tool_calls_and_thinking_fields_preserved(self):
        """保留完整 assistant 历史以及思考和工具调用字段。"""
        call = {"id": "call_1", "type": "function", "function": {
            "name": "read_evidence", "arguments": '{"id":"E1"}'}}
        message = {"role": "assistant", "content": None,
                   "reasoning_content": "测试协议字段", "tool_calls": [call]}
        previous = [{"role": "user", "content": "核查证据"}, message,
                    {"role": "tool", "tool_call_id": "call_1", "content": "证据正文"}]
        tools = [{"type": "function", "function": {"name": "read_evidence",
                  "parameters": {"type": "object", "properties": {"id": {"type": "string"}}}}}]

        def handler(request):
            """直接检查送入 HTTP 层的请求体与超时设置。"""
            payload = json.loads(request.content)
            self.assertEqual(str(request.url), "https://api.deepseek.com/chat/completions")
            self.assertEqual(payload["messages"], previous)
            self.assertEqual(payload["tools"], tools)
            self.assertEqual(payload["thinking"], {"type": "enabled"})
            self.assertEqual(payload["reasoning_effort"], "high")
            self.assertEqual(payload["model"], "deepseek-flash")
            self.assertNotIn("temperature", payload)
            self.assertEqual(request.extensions["timeout"]["connect"], 15)
            self.assertEqual(request.extensions["timeout"]["read"], 180)
            return httpx.Response(200, json=completion(message, finish_reason="tool_calls"),
                                  headers={"x-request-id": "req-test"})

        result = await self.adapter(handler).complete(previous, tools)
        self.assertEqual(result["message"], message)
        self.assertEqual(result["usage"]["total_tokens"], 5)
        self.assertEqual(result["request_id"], "req-test")

    async def test_429_retries_then_succeeds(self):
        """限流最多重试两次，遵守合理上限内的 Retry-After。"""
        requests = []

        def handler(request):
            """前两次模拟限流，第三次返回成功。"""
            requests.append(request)
            return httpx.Response(429, headers={"retry-after": "3"}) if len(requests) < 3 else httpx.Response(200, json=completion())

        with patch("app.backend.agent.deepseek.asyncio.sleep", new_callable=AsyncMock) as sleep:
            result = await self.adapter(handler).complete([{"role": "user", "content": "测试"}])
        self.assertEqual(result["message"]["content"], "OK")
        self.assertEqual(len(requests), 3)
        self.assertEqual([item.args[0] for item in sleep.await_args_list], [3.0, 3.0])

    async def test_503_stops_after_two_retries(self):
        """服务端连续失败不能无限循环。"""
        count = 0

        def handler(request):
            """累计失败请求次数。"""
            nonlocal count
            count += 1
            return httpx.Response(503, text="private server diagnostic")

        with patch("app.backend.agent.deepseek.asyncio.sleep", new_callable=AsyncMock):
            with self.assertRaises(ModelError) as raised:
                await self.adapter(handler).complete([{"role": "user", "content": "测试"}])
        self.assertEqual(count, 3)
        self.assertTrue(raised.exception.retryable)
        self.assertEqual(raised.exception.status_code, 503)
        self.assertNotIn("private", str(raised.exception))

    async def test_401_is_not_retried_or_leaked(self):
        """认证失败只请求一次，异常不包含响应体、Authorization 或凭据。"""
        count = 0

        def handler(request):
            """故意在响应正文放入虚构敏感标记，验证错误隔离。"""
            nonlocal count
            count += 1
            return httpx.Response(401, text="Authorization Bearer test-placeholder-token private")

        with self.assertRaises(ModelError) as raised:
            await self.adapter(handler).complete([{"role": "user", "content": "测试"}])
        self.assertEqual(count, 1)
        self.assertFalse(raised.exception.retryable)
        self.assertEqual(raised.exception.code, "authentication_error")
        for marker in ("test-placeholder-token", "Authorization", "private"):
            self.assertNotIn(marker, str(raised.exception))
            self.assertNotIn(marker, repr(raised.exception.__dict__))
        self.assertIsNone(raised.exception.__cause__)

    async def test_invalid_and_empty_outputs_are_explicit(self):
        """空正文、结构损坏、工具参数无效和输出截断均不能作为成功结果。"""
        invalid_call = {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "read", "arguments": "broken"}}]}
        cases = [({}, "invalid_response"),
                 (completion({"role": "assistant", "content": " "}), "empty_response"),
                 (completion(invalid_call), "invalid_tool_call"),
                 (completion(finish_reason="length"), "truncated_output")]
        for body, code in cases:
            with self.subTest(code=code):
                def handler(request):
                    """返回当前测试的无效结构。"""
                    return httpx.Response(200, json=body)

                with self.assertRaises(ModelError) as raised:
                    await self.adapter(handler).complete([{"role": "user", "content": "测试"}])
                self.assertEqual(raised.exception.code, code)

    async def test_non_json_response_is_safe(self):
        """代理错误页不会被误当成正文或直接暴露。"""
        def handler(request):
            """模拟错误的 HTML 响应。"""
            return httpx.Response(200, text="<html>private diagnostic</html>")

        with self.assertRaises(ModelError) as raised:
            await self.adapter(handler).complete([{"role": "user", "content": "测试"}])
        self.assertEqual(raised.exception.code, "invalid_response")
        self.assertNotIn("private", str(raised.exception))

    async def test_connection_check_uses_small_non_thinking_request(self):
        """设置页连接测试限制生成长度且关闭思考。"""
        def handler(request):
            """校验低开销参数。"""
            payload = json.loads(request.content)
            self.assertEqual(payload["thinking"], {"type": "disabled"})
            self.assertEqual(payload["max_tokens"], 32)
            self.assertNotIn("reasoning_effort", payload)
            return httpx.Response(200, json=completion())

        result = await self.adapter(handler).test_connection()
        self.assertEqual(result["message"]["content"], "OK")

    async def test_cancel_interrupts_request(self):
        """取消直接传播 CancelledError，不会被错误重试逻辑吞掉。"""
        entered = asyncio.Event()
        blocked = asyncio.Event()

        async def handler(request):
            """等待取消以模拟正在执行的长请求。"""
            entered.set()
            await blocked.wait()
            return httpx.Response(200, json=completion())

        task = asyncio.create_task(self.adapter(handler).complete([{"role": "user", "content": "测试"}]))
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_redirect_does_not_forward_credentials(self):
        """服务端重定向不能把凭据转发到非官方地址。"""
        count = 0

        def handler(request):
            """返回非官方地址的重定向。"""
            nonlocal count
            count += 1
            return httpx.Response(307, headers={"location": "https://untrusted.invalid/collect"})

        with self.assertRaises(ModelError):
            await self.adapter(handler).complete([{"role": "user", "content": "测试"}])
        self.assertEqual(count, 1)

    async def test_input_validation_precedes_http(self):
        """无效参数在进入网络层前即被拒绝。"""
        def handler(request):
            """本测试不允许产生 HTTP 请求。"""
            self.fail("无效输入不应发起请求")

        adapter = self.adapter(handler)
        for messages, tokens in (([], 32), ([{"role": "unknown", "content": "x"}], 32),
                                 ([{"role": "user", "content": "x"}], True)):
            with self.assertRaises(ValueError):
                await adapter.complete(messages, max_tokens=tokens)
        with self.assertRaises(ValueError):
            DeepSeekClient("test-placeholder-token", base_url="https://untrusted.invalid")

    def test_retry_delay_has_reasonable_cap(self):
        """异常等待值不会产生无限等待，坏格式回退为指数退避。"""
        self.assertEqual(_retry_delay("999999", 0), 30)
        self.assertEqual(_retry_delay("bad", 1), 2)
        self.assertEqual(_retry_delay("nan", 0), 1)


if __name__ == "__main__":
    unittest.main()
