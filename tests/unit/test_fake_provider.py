"""FakeProvider 的行为测试：剧本、诊断、故障注入、录制。"""

from __future__ import annotations

import time

import pytest

from reliable_agent.domain.errors import ErrorCode, ProviderError
from reliable_agent.domain.messages import ModelResponse, ToolCall, Usage
from reliable_agent.domain.protocols import ModelProvider
from reliable_agent.infrastructure.providers.fake import (
    FakeProvider,
    Fault,
    FaultKind,
    ScriptExhaustedError,
    ScriptMismatchError,
    Step,
    fault_step,
    text_step,
    tool_step,
)
from tests.contract.harness import make_request


def test_satisfies_provider_protocol() -> None:
    assert isinstance(FakeProvider([text_step("hi")]), ModelProvider)


async def test_returns_scripted_responses_in_order() -> None:
    provider = FakeProvider([text_step("first"), text_step("second")])

    assert (await provider.complete(make_request())).text == "first"
    assert (await provider.complete(make_request())).text == "second"
    assert provider.call_count == 2
    assert provider.remaining_steps == 0


async def test_records_requests_verbatim() -> None:
    provider = FakeProvider([text_step("ok"), text_step("ok")])
    first_request = make_request(request_id="req_a")
    second_request = make_request(request_id="req_b")

    await provider.complete(first_request)
    await provider.complete(second_request)

    assert [request.request_id for request in provider.requests] == ["req_a", "req_b"]
    assert provider.requests[0] is first_request


async def test_script_exhaustion_names_the_step_and_last_role() -> None:
    provider = FakeProvider([text_step("only one")])
    await provider.complete(make_request())

    with pytest.raises(ScriptExhaustedError) as excinfo:
        await provider.complete(make_request())

    message = str(excinfo.value)
    assert "第 2 次调用" in message
    assert "共 1 步" in message
    assert "role=user" in message


async def test_expect_model_mismatch_fails_fast() -> None:
    provider = FakeProvider([Step(response=ModelResponse("hi", [], "stop"), expect_model="gpt-x")])

    with pytest.raises(ScriptMismatchError) as excinfo:
        await provider.complete(make_request(model="test-model"))

    assert excinfo.value.field == "model"
    assert "gpt-x" in str(excinfo.value)


async def test_expect_last_role_mismatch_fails_fast() -> None:
    provider = FakeProvider(
        [Step(response=ModelResponse("hi", [], "stop"), expect_last_role="tool")]
    )

    with pytest.raises(ScriptMismatchError) as excinfo:
        await provider.complete(make_request())

    assert excinfo.value.field == "最后一条消息 role"


async def test_expectations_pass_when_they_match() -> None:
    provider = FakeProvider(
        [
            Step(
                response=ModelResponse("hi", [], "stop"),
                expect_model="test-model",
                expect_last_role="user",
            )
        ]
    )
    assert (await provider.complete(make_request(model="test-model"))).text == "hi"


@pytest.mark.parametrize(
    ("kind", "code", "retryable"),
    [
        (FaultKind.TIMEOUT, ErrorCode.TIMEOUT, True),
        (FaultKind.RATE_LIMIT, ErrorCode.RATE_LIMITED, True),
        (FaultKind.TRANSIENT, ErrorCode.TRANSIENT_FAILURE, True),
        (FaultKind.FATAL, ErrorCode.INTERNAL_ERROR, False),
    ],
)
async def test_fault_maps_to_provider_error(
    kind: FaultKind, code: ErrorCode, retryable: bool
) -> None:
    provider = FakeProvider([fault_step(kind)])

    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(make_request())

    assert excinfo.value.code is code
    assert excinfo.value.retryable is retryable


async def test_rate_limit_carries_retry_after() -> None:
    provider = FakeProvider([fault_step(FaultKind.RATE_LIMIT, retry_after_seconds=2.5)])

    with pytest.raises(ProviderError) as excinfo:
        await provider.complete(make_request())

    assert excinfo.value.retry_after_seconds == 2.5


async def test_fault_consumes_one_step_only() -> None:
    """故障不能被无限重放：第 2 次调用应拿到第 2 步的响应。"""
    provider = FakeProvider([fault_step(FaultKind.TRANSIENT), text_step("recovered")])

    with pytest.raises(ProviderError):
        await provider.complete(make_request())

    assert (await provider.complete(make_request())).text == "recovered"


async def test_delay_is_applied() -> None:
    provider = FakeProvider([Step(response=ModelResponse("slow", [], "stop"), delay_seconds=0.05)])

    started = time.monotonic()
    await provider.complete(make_request())
    assert time.monotonic() - started >= 0.05


async def test_usage_and_tool_calls_survive_scripting() -> None:
    call = ToolCall(id="call_1", name="read_file", arguments={"path": "a.py"})
    provider = FakeProvider(
        [
            Step(
                response=ModelResponse(
                    text=None,
                    tool_calls=[call],
                    finish_reason="tool_calls",
                    usage=Usage(10, 2),
                )
            )
        ]
    )

    response = await provider.complete(make_request())

    assert response.tool_calls[0].name == "read_file"
    assert response.usage is not None and response.usage.input_tokens == 10


def test_step_requires_exactly_one_of_response_or_fault() -> None:
    with pytest.raises(ValueError, match="response 或 fault"):
        Step()
    with pytest.raises(ValueError):
        Step(response=ModelResponse("x", [], "stop"), fault=Fault(FaultKind.TIMEOUT))


def test_step_rejects_negative_delay() -> None:
    with pytest.raises(ValueError):
        Step(response=ModelResponse("x", [], "stop"), delay_seconds=-1)


def test_helper_builders_produce_expected_shapes() -> None:
    call = ToolCall(id="call_1", name="search_text", arguments={"query": "TODO"})
    tool = tool_step(call)
    assert tool.response is not None
    assert tool.response.finish_reason == "tool_calls"
    assert len(tool.response.tool_calls) == 1

    text = text_step("done")
    assert text.response is not None and text.response.text == "done"
    assert text.response.tool_calls == ()
