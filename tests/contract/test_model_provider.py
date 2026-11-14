"""所有 ModelProvider 实现都必须通过的契约（规范 §14.1）。

本文件只依赖 domain 类型与 `ProviderHarness`，不 import 任何具体实现；
新增 Provider 时把它的 harness 加进 `HARNESSES` 即可自动纳入契约。
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from reliable_agent.domain.ids import new_id, to_iso, utc_now
from reliable_agent.domain.messages import Message, ModelResponse, ToolCall, Usage
from tests.contract.harness import ProviderHarness, fake_harness, make_request
from tests.contract.openai_harness import openai_harness

HARNESSES = [
    pytest.param(fake_harness, id="fake"),
    pytest.param(openai_harness, id="openai-compatible"),
]

# 模块级参数化：新增 Provider harness 后，本文件所有契约测试自动覆盖它。
pytestmark = pytest.mark.parametrize("harness", HARNESSES)


def tool_call(name: str = "read_file", arguments: dict[str, object] | None = None) -> ToolCall:
    return ToolCall(id=new_id("call"), name=name, arguments=arguments or {"path": "a.py"})


async def test_returns_text_response(harness: ProviderHarness) -> None:
    provider = harness([ModelResponse(text="三个键", tool_calls=[], finish_reason="stop")])

    response = await provider.complete(make_request())

    assert response.text == "三个键"
    assert response.finish_reason == "stop"
    assert response.tool_calls == ()
    assert response.has_tool_calls is False


async def test_tool_calls_are_well_formed(harness: ProviderHarness) -> None:
    call = tool_call()
    provider = harness([ModelResponse(text=None, tool_calls=[call], finish_reason="tool_calls")])

    response = await provider.complete(make_request())

    assert len(response.tool_calls) == 1
    returned = response.tool_calls[0]
    assert returned.id
    assert returned.name == "read_file"
    assert isinstance(returned.arguments, Mapping)
    assert response.has_tool_calls is True


async def test_tool_result_round_trip(harness: ProviderHarness) -> None:
    """工具结果以 role=tool + 相同 tool_call_id 回填后，Provider 必须接受并继续。"""
    call = tool_call()
    provider = harness(
        [
            ModelResponse(text=None, tool_calls=[call], finish_reason="tool_calls"),
            ModelResponse(text="配置文件有 3 个键", tool_calls=[], finish_reason="stop"),
        ]
    )
    first = await provider.complete(make_request())

    transcript = [
        Message(
            id=new_id("msg"),
            role="user",
            content="列出配置文件里的键名",
            created_at=to_iso(utc_now()),
        ),
        Message(
            id=new_id("msg"),
            role="assistant",
            content="",
            created_at=to_iso(utc_now()),
        ),
        Message(
            id=new_id("msg"),
            role="tool",
            content='{"keys": ["a", "b", "c"]}',
            created_at=to_iso(utc_now()),
            tool_call_id=first.tool_calls[0].id,
        ),
    ]
    second = await provider.complete(make_request(messages=transcript))

    assert second.text == "配置文件有 3 个键"
    assert second.tool_calls == ()


async def test_usage_is_passed_through(harness: ProviderHarness) -> None:
    provider = harness(
        [
            ModelResponse(
                text="ok",
                tool_calls=[],
                finish_reason="stop",
                usage=Usage(input_tokens=12, output_tokens=3),
            )
        ]
    )

    response = await provider.complete(make_request())

    assert response.usage is not None
    assert response.usage.input_tokens == 12
    assert response.usage.output_tokens == 3


async def test_stream_is_deferred_not_faked(harness: ProviderHarness) -> None:
    """ADR-0003 §4：未实现流式时必须显式失败，不得返回空流伪装支持。"""
    provider = harness([ModelResponse(text="x", tool_calls=[], finish_reason="stop")])

    with pytest.raises(NotImplementedError):
        provider.stream(make_request())
