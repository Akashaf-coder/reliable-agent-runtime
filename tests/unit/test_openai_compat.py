"""OpenAI-compatible 适配器的映射、重试与降级行为。

所有 HTTP 交互都走 `httpx.MockTransport`，不联网；响应体取自
`tests/fixtures/provider/` 下的录制样本。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest

from reliable_agent.domain.errors import ErrorCode, ProviderError
from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.domain.messages import Message, ModelRequest, ToolCall
from reliable_agent.infrastructure.providers.openai_compat import OpenAICompatibleProvider
from tests.factories import make_message

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "provider"
BASE_URL = "https://api.test/v1"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class _Sleeper:
    __slots__ = ("calls",)

    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


class _Server:
    """按顺序返回预设响应，并记录请求。"""

    def __init__(self, replies: Sequence[tuple[int, Any, Mapping[str, str] | None]]) -> None:
        self.requests: list[httpx.Request] = []
        self._replies = list(replies)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self._replies:
            raise AssertionError("MockTransport 收到超出预期的请求")
        status, body, headers = self._replies.pop(0)
        head = dict(headers or {})
        if isinstance(body, (dict, list)):
            return httpx.Response(status, json=body, headers=head)
        return httpx.Response(status, content=str(body).encode("utf-8"), headers=head)


def build_provider(
    server: _Server,
    *,
    sleeper: _Sleeper | None = None,
    api_key: str | None = "sk-test",
    **kwargs: Any,
) -> tuple[OpenAICompatibleProvider, _Sleeper]:
    sleeper = sleeper or _Sleeper()
    provider = OpenAICompatibleProvider(
        base_url=BASE_URL,
        api_key=api_key,
        transport=httpx.MockTransport(server),
        sleep=sleeper,
        rand=lambda: 0.0,
        **kwargs,
    )
    return provider, sleeper


def request_with(
    messages: Sequence[Message] | None = None,
    *,
    tools: Sequence[Mapping[str, Any]] | None = None,
    temperature: float | None = None,
    max_output_tokens: int | None = None,
) -> ModelRequest:
    return ModelRequest(
        messages=list(messages) if messages is not None else [make_message(content="问题")],
        tools=list(tools or []),
        model="gpt-test",
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        request_id="req_test",
    )


def tool_schema() -> Mapping[str, Any]:
    return {
        "name": "read_file",
        "description": "读取文件",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        },
        "risk": "low",
        "side_effect": "none",
    }


def sent_body(server: _Server, index: int = 0) -> Mapping[str, Any]:
    raw = server.requests[index].content
    parsed = json.loads(raw)
    assert isinstance(parsed, Mapping)
    return parsed


# ---- 响应解析 -------------------------------------------------------------


async def test_text_response_is_mapped() -> None:
    server = _Server([(200, fixture("chat_text.json"), None)])
    provider, _ = build_provider(server)

    response = await provider.complete(request_with())
    await provider.aclose()

    assert response.text == "配置文件有三个键。"
    assert response.finish_reason == "stop"
    assert response.tool_calls == ()
    assert response.usage is not None
    assert response.usage.input_tokens == 42
    assert response.usage.output_tokens == 11
    assert response.provider_metadata["response_id"] == "chatcmpl-rec-001"


async def test_tool_call_arguments_are_parsed() -> None:
    server = _Server([(200, fixture("chat_tool_call.json"), None)])
    provider, _ = build_provider(server)

    response = await provider.complete(request_with())
    await provider.aclose()

    assert response.finish_reason == "tool_calls"
    assert len(response.tool_calls) == 1
    call = response.tool_calls[0]
    assert call.id == "call_rec_1"
    assert call.name == "read_file"
    assert dict(call.arguments) == {"path": "config.py"}


async def test_malformed_arguments_degrade_instead_of_crashing() -> None:
    server = _Server([(200, fixture("chat_malformed_arguments.json"), None)])
    provider, _ = build_provider(server)

    response = await provider.complete(request_with())
    await provider.aclose()

    call = response.tool_calls[0]
    assert dict(call.arguments) == {}
    assert response.provider_metadata["degraded_tool_calls"] == ["call_bad_1"]


async def test_missing_tool_call_id_is_synthesized() -> None:
    payload = fixture("chat_tool_call.json")
    del payload["choices"][0]["message"]["tool_calls"][0]["id"]
    server = _Server([(200, payload, None)])
    provider, _ = build_provider(server)

    response = await provider.complete(request_with())
    await provider.aclose()

    assert response.tool_calls[0].id.startswith("call_")


async def test_missing_tool_name_is_an_error() -> None:
    payload = fixture("chat_tool_call.json")
    del payload["choices"][0]["message"]["tool_calls"][0]["function"]["name"]
    server = _Server([(200, payload, None)])
    provider, _ = build_provider(server)

    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(request_with())
    await provider.aclose()

    assert excinfo.value.code is ErrorCode.INTERNAL_ERROR
    assert excinfo.value.retryable is False


@pytest.mark.parametrize(
    "body",
    [
        {"choices": []},
        {"no_choices": True},
        b"not json at all",
        {"choices": [{"message": "not-a-mapping"}]},
    ],
)
async def test_malformed_bodies_raise_provider_error(body: Any) -> None:
    server = _Server([(200, body, None)])
    provider, _ = build_provider(server)

    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(request_with())
    await provider.aclose()

    assert excinfo.value.code is ErrorCode.INTERNAL_ERROR
    assert excinfo.value.retryable is False


async def test_missing_usage_maps_to_none() -> None:
    payload = fixture("chat_text.json")
    del payload["usage"]
    server = _Server([(200, payload, None)])
    provider, _ = build_provider(server)

    response = await provider.complete(request_with())
    await provider.aclose()

    assert response.usage is None


async def test_missing_finish_reason_defaults_to_stop() -> None:
    payload = fixture("chat_text.json")
    del payload["choices"][0]["finish_reason"]
    server = _Server([(200, payload, None)])
    provider, _ = build_provider(server)

    response = await provider.complete(request_with())
    await provider.aclose()

    assert response.finish_reason == "stop"


# ---- 请求映射 -------------------------------------------------------------


async def test_request_body_mapping() -> None:
    server = _Server([(200, fixture("chat_text.json"), None)])
    provider, _ = build_provider(server)

    await provider.complete(
        request_with(tools=[tool_schema()], temperature=0.2, max_output_tokens=256)
    )
    await provider.aclose()

    request = server.requests[0]
    assert str(request.url) == f"{BASE_URL}/chat/completions"
    body = sent_body(server)
    assert body["model"] == "gpt-test"
    assert body["stream"] is False
    assert body["temperature"] == 0.2
    assert body["max_tokens"] == 256
    assert body["tools"][0]["function"]["name"] == "read_file"
    assert body["tools"][0]["function"]["parameters"]["additionalProperties"] is False
    assert body["messages"] == [{"role": "user", "content": "问题"}]


async def test_assistant_tool_calls_are_rebuilt_from_metadata() -> None:
    server = _Server([(200, fixture("chat_text.json"), None)])
    provider, _ = build_provider(server)
    assistant = Message(
        id="msg_a",
        role="assistant",
        content="",
        created_at=to_iso(utc_now()),
        metadata={
            "tool_calls": [{"id": "call_1", "name": "read_file", "arguments": {"path": "a.py"}}]
        },
    )
    tool_message = Message(
        id="msg_t",
        role="tool",
        content='{"ok": true}',
        created_at=to_iso(utc_now()),
        tool_call_id="call_1",
    )

    await provider.complete(request_with([assistant, tool_message]))
    await provider.aclose()

    wire = sent_body(server)["messages"]
    assert wire[0]["tool_calls"][0]["id"] == "call_1"
    assert json.loads(wire[0]["tool_calls"][0]["function"]["arguments"]) == {"path": "a.py"}
    assert wire[1] == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": '{"ok": true}',
    }


async def test_authorization_header_uses_api_key() -> None:
    server = _Server(
        [(200, fixture("chat_text.json"), None), (200, fixture("chat_text.json"), None)]
    )
    provider, _ = build_provider(server, api_key="sk-secret")
    await provider.complete(request_with())
    await provider.aclose()
    assert server.requests[0].headers["Authorization"] == "Bearer sk-secret"

    anonymous, _ = build_provider(server, api_key=None)
    await anonymous.complete(request_with())
    await anonymous.aclose()
    assert "Authorization" not in server.requests[1].headers


async def test_tools_are_omitted_when_empty() -> None:
    server = _Server([(200, fixture("chat_text.json"), None)])
    provider, _ = build_provider(server)

    await provider.complete(request_with())
    await provider.aclose()

    assert "tools" not in sent_body(server)


# ---- 重试与错误 -----------------------------------------------------------


async def test_rate_limit_is_retried_then_succeeds() -> None:
    server = _Server(
        [
            (429, fixture("rate_limit.json"), None),
            (200, fixture("chat_text.json"), None),
        ]
    )
    provider, sleeper = build_provider(server)

    response = await provider.complete(request_with())
    await provider.aclose()

    assert response.text == "配置文件有三个键。"
    assert len(server.requests) == 2
    assert sleeper.calls == [0.5]


async def test_retry_after_header_is_honored() -> None:
    server = _Server(
        [
            (429, fixture("rate_limit.json"), {"Retry-After": "1.5"}),
            (200, fixture("chat_text.json"), None),
        ]
    )
    provider, sleeper = build_provider(server)

    await provider.complete(request_with())
    await provider.aclose()

    assert sleeper.calls == [1.5]


async def test_server_errors_are_retried_up_to_the_limit() -> None:
    payload = {"error": {"message": "boom"}}
    server = _Server([(500, payload, None)] * 3)
    provider, sleeper = build_provider(server, max_attempts=3)

    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(request_with())
    await provider.aclose()

    assert excinfo.value.code is ErrorCode.TRANSIENT_FAILURE
    assert excinfo.value.retryable is True
    assert len(server.requests) == 3
    assert sleeper.calls == [0.5, 1.0]


async def test_auth_failure_is_not_retried() -> None:
    server = _Server([(401, {"error": {"message": "bad key"}}, None)] * 3)
    provider, sleeper = build_provider(server)

    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(request_with())
    await provider.aclose()

    assert excinfo.value.code is ErrorCode.PERMISSION_DENIED
    assert len(server.requests) == 1
    assert sleeper.calls == []


async def test_bad_request_is_not_retried() -> None:
    server = _Server([(400, {"error": {"message": "bad payload"}}, None)] * 3)
    provider, sleeper = build_provider(server)

    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(request_with())
    await provider.aclose()

    assert excinfo.value.code is ErrorCode.INVALID_ARGUMENTS
    assert len(server.requests) == 1
    assert sleeper.calls == []


async def test_timeout_is_retried() -> None:
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise httpx.ConnectTimeout("timed out", request=request)
        return httpx.Response(200, json=fixture("chat_text.json"))

    provider = OpenAICompatibleProvider(
        base_url=BASE_URL,
        api_key="sk-test",
        transport=httpx.MockTransport(handler),
        sleep=_Sleeper(),
        rand=lambda: 0.0,
    )

    response = await provider.complete(request_with())
    await provider.aclose()

    assert response.text
    assert attempts["count"] == 2


async def test_connect_error_exhausts_retries() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns down", request=request)

    provider = OpenAICompatibleProvider(
        base_url=BASE_URL,
        api_key="sk-test",
        transport=httpx.MockTransport(handler),
        sleep=_Sleeper(),
        rand=lambda: 0.0,
        max_attempts=2,
    )

    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(request_with())
    await provider.aclose()

    assert excinfo.value.code is ErrorCode.TRANSIENT_FAILURE
    assert excinfo.value.retryable is True


async def test_stream_is_not_faked() -> None:
    provider = OpenAICompatibleProvider(
        base_url=BASE_URL,
        transport=httpx.MockTransport(lambda request: httpx.Response(200)),
    )

    with pytest.raises(NotImplementedError):
        provider.stream(request_with())
    await provider.aclose()


async def test_contract_with_tool_round_trip() -> None:
    """用真实适配器跑一遍"工具结果回填"的形状，确认 role/tool_call_id 不丢。"""
    server = _Server([(200, fixture("chat_text.json"), None)])
    provider, _ = build_provider(server)
    assistant = Message(
        id="msg_a",
        role="assistant",
        content="",
        created_at=to_iso(utc_now()),
        metadata={"tool_calls": [{"id": "call_9", "name": "read_file", "arguments": {}}]},
    )
    tool_message = Message(
        id="msg_t",
        role="tool",
        content="{}",
        created_at=to_iso(utc_now()),
        tool_call_id="call_9",
    )

    await provider.complete(request_with([assistant, tool_message]))
    await provider.aclose()

    wire = sent_body(server)["messages"]
    assert [item["role"] for item in wire] == ["assistant", "tool"]
    assert wire[1]["tool_call_id"] == "call_9"


async def test_tool_call_object_shape_matches_domain_type() -> None:
    server = _Server([(200, fixture("chat_tool_call.json"), None)])
    provider, _ = build_provider(server)

    response = await provider.complete(request_with())
    await provider.aclose()

    assert isinstance(response.tool_calls[0], ToolCall)
