"""消息与模型请求/响应类型契约（规范 §5、§6.1）。"""

from __future__ import annotations

import pytest

from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.domain.messages import Message, ModelRequest, ModelResponse, ToolCall, Usage
from tests.factories import make_message, make_tool_call

# ---- Message --------------------------------------------------------------


def test_message_accepts_all_spec_roles() -> None:
    for role in ("system", "user", "assistant"):
        assert make_message(role=role).role == role
    tool_message = make_message(role="tool", tool_call_id="call_1")
    assert tool_message.tool_call_id == "call_1"


def test_message_rejects_unknown_role() -> None:
    with pytest.raises(DomainValidationError):
        make_message(role="developer")


def test_message_rejects_empty_id() -> None:
    with pytest.raises(DomainValidationError):
        Message(id="", role="user", content="hi", created_at=make_message().created_at)


def test_tool_message_requires_tool_call_id() -> None:
    with pytest.raises(DomainValidationError, match="tool_call_id"):
        make_message(role="tool")


def test_non_tool_message_rejects_tool_call_id() -> None:
    with pytest.raises(DomainValidationError, match="tool_call_id"):
        make_message(role="assistant", tool_call_id="call_1")


def test_message_rejects_non_iso_created_at() -> None:
    message = make_message()
    with pytest.raises(ValueError):
        type(message)(
            id=message.id,
            role="user",
            content="hi",
            created_at="2026-11-11 14:30",
        )


def test_message_metadata_is_frozen() -> None:
    message = make_message()
    payload = {"k": 1}
    rebuilt = type(message)(
        id=message.id,
        role="user",
        content="hi",
        created_at=message.created_at,
        metadata=payload,
    )
    with pytest.raises(TypeError):
        rebuilt.metadata["k"] = 2  # type: ignore[index]
    assert payload == {"k": 1}


# ---- ToolCall -------------------------------------------------------------


def test_tool_call_arguments_are_frozen() -> None:
    call = make_tool_call(arguments={"path": "a.py"})
    with pytest.raises(TypeError):
        call.arguments["path"] = "b.py"  # type: ignore[index]


def test_tool_call_rejects_empty_name() -> None:
    with pytest.raises(DomainValidationError):
        ToolCall(id="call_1", name="", arguments={})


# ---- Usage ----------------------------------------------------------------


def test_usage_allows_unknown() -> None:
    assert Usage().input_tokens is None


@pytest.mark.parametrize("bad", [-1, True])
def test_usage_rejects_negative_or_bool(bad: int) -> None:
    with pytest.raises(DomainValidationError):
        Usage(input_tokens=bad)


# ---- ModelResponse --------------------------------------------------------


def test_model_response_normalizes_tool_calls_to_tuple() -> None:
    response = ModelResponse(
        text=None,
        tool_calls=[make_tool_call()],
        finish_reason="tool_calls",
    )
    assert isinstance(response.tool_calls, tuple)
    assert response.has_tool_calls is True


def test_model_response_rejects_empty_finish_reason() -> None:
    with pytest.raises(DomainValidationError):
        ModelResponse(text="hi", tool_calls=[], finish_reason="")


def test_model_response_provider_metadata_frozen() -> None:
    response = ModelResponse(
        text="hi",
        tool_calls=[],
        finish_reason="stop",
        provider_metadata={"raw_id": "x"},
    )
    with pytest.raises(TypeError):
        response.provider_metadata["raw_id"] = "y"  # type: ignore[index]


# ---- ModelRequest ---------------------------------------------------------


def test_model_request_freezes_sequences() -> None:
    request = ModelRequest(
        messages=[make_message()],
        tools=[{"name": "read_file"}],
        model="test-model",
    )
    assert isinstance(request.messages, tuple)
    assert isinstance(request.tools, tuple)


def test_model_request_rejects_empty_messages() -> None:
    with pytest.raises(DomainValidationError):
        ModelRequest(messages=[], tools=[], model="test-model")


@pytest.mark.parametrize("temperature", [-0.1, 2.1])
def test_model_request_rejects_out_of_range_temperature(temperature: float) -> None:
    with pytest.raises(DomainValidationError):
        ModelRequest(
            messages=[make_message()],
            tools=[],
            model="test-model",
            temperature=temperature,
        )


def test_model_request_rejects_non_positive_output_tokens() -> None:
    with pytest.raises(DomainValidationError):
        ModelRequest(
            messages=[make_message()],
            tools=[],
            model="test-model",
            max_output_tokens=0,
        )
