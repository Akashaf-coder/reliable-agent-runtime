"""OpenAI-compatible Chat Completions 适配器（ADR-0003 §1）。

约定：

- 只用 `httpx`，不引入任何供应商 SDK；供应商专有结构只出现在本文件。
- 重试只发生在明确的瞬时失败上：连接错误、超时、429、5xx（ADR-0003 §6）。
- 工具参数是 JSON 字符串，解析失败时**降级为 `arguments={}`** 并在
  `provider_metadata` 里留下证据，让循环拿到 `invalid_arguments` 反馈给模型，
  而不是让整个 run 炸掉。
- 流式按 ADR-0003 §4 延后，`stream()` 显式抛 `NotImplementedError`。
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, Final

import httpx

from reliable_agent.domain.errors import ErrorCode, ProviderError
from reliable_agent.domain.ids import new_id
from reliable_agent.domain.messages import (
    Message,
    ModelEvent,
    ModelRequest,
    ModelResponse,
    ToolCall,
    Usage,
)

# 默认端点；DeepSeek / OpenRouter / 本地兼容层都走同一套路径。
_DEFAULT_BASE_URL: Final[str] = "https://api.openai.com/v1"


class OpenAICompatibleProvider:
    """把统一请求翻译成 `chat/completions` 调用。"""

    def __init__(
        self,
        *,
        base_url: str = _DEFAULT_BASE_URL,
        api_key: str | None = None,
        timeout_seconds: float = 60.0,
        max_attempts: int = 3,
        backoff_seconds: float = 0.5,
        max_backoff_seconds: float = 8.0,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rand: Callable[[], float] = random.random,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts 至少为 1")
        if backoff_seconds < 0:
            raise ValueError("backoff_seconds 不能为负")
        self._api_key = api_key
        self._max_attempts = max_attempts
        self._backoff = backoff_seconds
        self._max_backoff = max_backoff_seconds
        self._sleep = sleep
        self._rand = rand
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=_normalize_base_url(base_url),
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
        )

    # ---- ModelProvider ----------------------------------------------------

    async def complete(self, request: ModelRequest) -> ModelResponse:
        payload = self._build_payload(request)
        data = await self._post_with_retries(payload)
        return self._parse_response(data)

    def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        raise NotImplementedError("流式尚未实现（ADR-0003 §4）；请使用 complete()")

    async def aclose(self) -> None:
        """关闭自建的 HTTP 客户端；外部注入的客户端由调用方负责。"""
        if self._owns_client:
            await self._client.aclose()

    # ---- 请求构造 ---------------------------------------------------------

    def _build_payload(self, request: ModelRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": [self._message_to_wire(message) for message in request.messages],
            "stream": False,
        }
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool["name"],
                        "description": tool["description"],
                        "parameters": dict(tool["input_schema"]),
                    },
                }
                for tool in request.tools
            ]
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.max_output_tokens is not None:
            payload["max_tokens"] = request.max_output_tokens
        return payload

    def _message_to_wire(self, message: Message) -> dict[str, Any]:
        if message.role == "tool":
            return {
                "role": "tool",
                "tool_call_id": message.tool_call_id,
                "content": message.content,
            }

        if message.role == "assistant":
            wire: dict[str, Any] = {
                "role": "assistant",
                "content": message.content or None,
            }
            recorded = message.metadata.get("tool_calls")
            if recorded:
                wire["tool_calls"] = [
                    {
                        "id": call["id"],
                        "type": "function",
                        "function": {
                            "name": call["name"],
                            "arguments": json.dumps(call["arguments"], ensure_ascii=False),
                        },
                    }
                    for call in recorded
                ]
            return wire

        return {"role": message.role, "content": message.content}

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    # ---- 传输与重试 -------------------------------------------------------

    async def _post_with_retries(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        for attempt in range(1, self._max_attempts + 1):
            error: ProviderError | None = None
            try:
                response = await self._client.post(
                    "chat/completions", json=payload, headers=self._headers()
                )
            except httpx.TimeoutException as exc:
                error = ProviderError(ErrorCode.TIMEOUT, f"请求超时: {exc}", retryable=True)
            except httpx.TransportError as exc:
                error = ProviderError(
                    ErrorCode.TRANSIENT_FAILURE, f"连接失败: {exc}", retryable=True
                )
            else:
                if 200 <= response.status_code < 300:
                    return self._decode_json(response)
                error = self._error_for_status(response)
                if not error.retryable:
                    raise error

            if attempt >= self._max_attempts:
                assert error is not None
                raise error
            assert error is not None
            await self._sleep(self._delay(attempt, error))

        raise AssertionError("不可达：重试循环必须以返回或抛出结束")

    def _decode_json(self, response: httpx.Response) -> Mapping[str, Any]:
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                ErrorCode.INTERNAL_ERROR, "响应不是合法 JSON", retryable=False
            ) from exc
        if not isinstance(data, Mapping):
            raise ProviderError(ErrorCode.INTERNAL_ERROR, "响应顶层不是对象", retryable=False)
        return data

    def _error_for_status(self, response: httpx.Response) -> ProviderError:
        detail = _extract_error_message(response)
        code = response.status_code
        if code == 429:
            return ProviderError(
                ErrorCode.RATE_LIMITED,
                f"限流（429）：{detail}",
                retryable=True,
                retry_after_seconds=_retry_after(response),
            )
        if code >= 500:
            return ProviderError(
                ErrorCode.TRANSIENT_FAILURE, f"供应商 {code} 错误：{detail}", retryable=True
            )
        if code in (401, 403):
            return ProviderError(
                ErrorCode.PERMISSION_DENIED, f"鉴权失败（{code}）：{detail}", retryable=False
            )
        if code in (400, 404, 422):
            return ProviderError(
                ErrorCode.INVALID_ARGUMENTS, f"请求被拒绝（{code}）：{detail}", retryable=False
            )
        return ProviderError(
            ErrorCode.INTERNAL_ERROR, f"未预期的状态码 {code}：{detail}", retryable=False
        )

    def _delay(self, attempt: int, error: ProviderError) -> float:
        if error.retry_after_seconds is not None:
            return float(min(error.retry_after_seconds, self._max_backoff))
        base = float(self._backoff) * (2.0 ** (attempt - 1))
        jittered = base * (1.0 + 0.2 * float(self._rand()))
        return float(min(jittered, self._max_backoff))

    # ---- 响应解析 ---------------------------------------------------------

    def _parse_response(self, data: Mapping[str, Any]) -> ModelResponse:
        choices = data.get("choices")
        if not isinstance(choices, Sequence) or not choices:
            raise ProviderError(ErrorCode.INTERNAL_ERROR, "响应缺少 choices", retryable=False)
        choice = choices[0]
        if not isinstance(choice, Mapping):
            raise ProviderError(ErrorCode.INTERNAL_ERROR, "choices[0] 不是对象", retryable=False)

        message = choice.get("message") or {}
        if not isinstance(message, Mapping):
            raise ProviderError(ErrorCode.INTERNAL_ERROR, "message 不是对象", retryable=False)

        tool_calls, degraded = self._parse_tool_calls(message.get("tool_calls"))
        usage = _parse_usage(data.get("usage"))
        text = message.get("content")
        finish_reason = choice.get("finish_reason") or "stop"

        metadata: dict[str, Any] = {
            "provider": "openai_compatible",
            "response_id": data.get("id"),
            "model": data.get("model"),
            "raw_finish_reason": choice.get("finish_reason"),
        }
        if degraded:
            metadata["degraded_tool_calls"] = degraded

        return ModelResponse(
            text=text if isinstance(text, str) else None,
            tool_calls=tool_calls,
            finish_reason=str(finish_reason),
            usage=usage,
            provider_metadata=metadata,
        )

    def _parse_tool_calls(self, raw_calls: Any) -> tuple[list[ToolCall], list[str]]:
        if not raw_calls:
            return [], []
        if not isinstance(raw_calls, Sequence):
            raise ProviderError(ErrorCode.INTERNAL_ERROR, "tool_calls 不是数组", retryable=False)

        parsed: list[ToolCall] = []
        degraded: list[str] = []
        for raw in raw_calls:
            if not isinstance(raw, Mapping):
                raise ProviderError(
                    ErrorCode.INTERNAL_ERROR, "tool_calls 元素不是对象", retryable=False
                )
            function = raw.get("function") or {}
            if not isinstance(function, Mapping):
                raise ProviderError(
                    ErrorCode.INTERNAL_ERROR, "tool_call.function 不是对象", retryable=False
                )
            name = function.get("name")
            if not isinstance(name, str) or not name:
                raise ProviderError(
                    ErrorCode.INTERNAL_ERROR, "tool_call 缺少函数名", retryable=False
                )

            call_id = raw.get("id")
            if not isinstance(call_id, str) or not call_id:
                # 部分兼容层不返回 id；合成一个，保证工具结果仍能配对。
                call_id = new_id("call")

            arguments, ok = _parse_arguments(function.get("arguments"))
            if not ok:
                degraded.append(call_id)
            parsed.append(ToolCall(id=call_id, name=name, arguments=arguments))

        return parsed, degraded


# ---- 模块级工具函数 -------------------------------------------------------


def _normalize_base_url(base_url: str) -> str:
    normalized = base_url.rstrip("/") + "/"
    return normalized


def _parse_arguments(raw: Any) -> tuple[Mapping[str, Any], bool]:
    if raw is None or raw == "":
        return MappingProxyType({}), True
    if isinstance(raw, Mapping):
        return MappingProxyType(dict(raw)), True
    if not isinstance(raw, str):
        return MappingProxyType({}), False
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return MappingProxyType({}), False
    if not isinstance(parsed, Mapping):
        return MappingProxyType({}), False
    return MappingProxyType(dict(parsed)), True


def _parse_usage(raw: Any) -> Usage | None:
    if not isinstance(raw, Mapping):
        return None
    prompt = raw.get("prompt_tokens")
    completion = raw.get("completion_tokens")
    return Usage(
        input_tokens=prompt if isinstance(prompt, int) and not isinstance(prompt, bool) else None,
        output_tokens=completion
        if isinstance(completion, int) and not isinstance(completion, bool)
        else None,
    )


def _extract_error_message(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(data, Mapping):
        error = data.get("error")
        if isinstance(error, Mapping):
            message = error.get("message")
            if isinstance(message, str):
                return message[:200]
        if isinstance(error, str):
            return error[:200]
    return str(data)[:200]


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value > 0 else None
