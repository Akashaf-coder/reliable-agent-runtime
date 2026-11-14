"""确定性 AgentLoop 的行为与不变量（规范 §6.2、§14.2；ADR-0005）。"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from reliable_agent.application.agent_loop import DefaultAgentLoop
from reliable_agent.application.conversation_guard import InMemoryConversationGuard
from reliable_agent.application.event_sinks import InMemoryEventSink
from reliable_agent.application.policy import StaticRiskPolicy
from reliable_agent.application.tool_registry import InMemoryToolRegistry
from reliable_agent.domain.context import CancelToken, ToolContext
from reliable_agent.domain.errors import ErrorCode, ToolError
from reliable_agent.domain.events import EventType, RuntimeEvent
from reliable_agent.domain.messages import ModelResponse, ToolCall
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.state import (
    ConversationBusyError,
    ConversationState,
    RunLimits,
    RunNotActiveError,
    RunStatus,
    RunTermination,
)
from reliable_agent.domain.tools import ToolResult, ToolResultStatus
from reliable_agent.infrastructure.providers.fake import (
    FakeProvider,
    FaultKind,
    Step,
    fault_step,
    text_step,
    tool_step,
)
from tests.factories import make_message, make_state

CALL_ID = "call_test"


class _RecordingTool:
    """最小工具：记录调用参数，可按需返回失败。"""

    name = "read_file"
    description = "读取文件"
    input_schema: Mapping[str, Any] = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
        "additionalProperties": False,
    }
    risk = Risk.LOW
    side_effect = SideEffect.NONE

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[Mapping[str, Any]] = []
        self._fail = fail

    async def execute(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls.append(arguments)
        if self._fail:
            return ToolResult.failure(
                ctx.tool_call_id, ToolError.of(ErrorCode.EXECUTION_FAILED, "磁盘错误")
            )
        return ToolResult.success(ctx.tool_call_id, output={"content": "file body"})


class _AdvancingClock:
    """每次读取都前进固定步长，让 deadline 判定确定性地触发。"""

    def __init__(self, step: timedelta, start: datetime | None = None) -> None:
        self._current = start or datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
        self._step = step

    def __call__(self) -> datetime:
        value = self._current
        self._current = value + self._step
        return value


def _registry(tool: Any = None) -> InMemoryToolRegistry:
    registry = InMemoryToolRegistry(StaticRiskPolicy())
    registry.register(tool or _RecordingTool())
    return registry


def _loop(
    provider: FakeProvider,
    *,
    registry: InMemoryToolRegistry | None = None,
    events: Any = None,
    guard: InMemoryConversationGuard | None = None,
    cancel_token: CancelToken | None = None,
    now: Any = None,
) -> DefaultAgentLoop:
    return DefaultAgentLoop(
        provider=provider,
        tools=registry or _registry(),
        guard=guard or InMemoryConversationGuard(),
        workspace_root=Path("/tmp"),
        model="test-model",
        events=events,
        cancel_token=cancel_token,
        now=now,
        monotonic=lambda: 0.0,
    )


def _state_with_user(content: str = "看看配置") -> ConversationState:
    state = make_state(RunStatus.CREATED)
    state.append_message(make_message(content=content))
    return state


def _call(call_id: str = CALL_ID, name: str = "read_file") -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments={"path": "a.py"})


def _slow_step(seconds: float) -> Step:
    return Step(
        response=ModelResponse(text="slow", tool_calls=[], finish_reason="stop"),
        delay_seconds=seconds,
    )


# ---- 成功路径 -------------------------------------------------------------


async def test_final_answer_completes_run() -> None:
    state = _state_with_user()
    loop = _loop(FakeProvider([text_step("答案在 config.py")]))

    result = await loop.run(state, RunLimits(max_steps=5))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert result.status is RunStatus.COMPLETED
    assert result.text == "答案在 config.py"
    assert result.steps == 1
    assert result.tool_calls == 0
    assert state.status is RunStatus.COMPLETED
    assert state.summary == "答案在 config.py"


async def test_tool_call_is_paired_with_single_result() -> None:
    state = _state_with_user()
    provider = FakeProvider([tool_step(_call()), text_step("读完了")])

    result = await _loop(provider).run(state, RunLimits(max_steps=5))

    tool_messages = [message for message in state.messages if message.role == "tool"]
    assert len(tool_messages) == 1
    assert tool_messages[0].tool_call_id == CALL_ID
    assert result.termination is RunTermination.FINAL_ANSWER
    assert result.tool_calls == 1


async def test_assistant_message_records_tool_calls_metadata() -> None:
    state = _state_with_user()
    provider = FakeProvider([tool_step(_call()), text_step("ok")])

    await _loop(provider).run(state, RunLimits(max_steps=5))

    assistant = [message for message in state.messages if message.role == "assistant"]
    assert assistant[0].metadata["tool_calls"][0]["id"] == CALL_ID
    assert assistant[0].metadata["tool_calls"][0]["name"] == "read_file"


async def test_tool_result_is_rendered_for_the_model() -> None:
    state = _state_with_user()
    provider = FakeProvider([tool_step(_call()), text_step("ok")])

    await _loop(provider).run(state, RunLimits(max_steps=5))

    tool_message = next(message for message in state.messages if message.role == "tool")
    assert '"status": "success"' in tool_message.content
    assert "file body" in tool_message.content


# ---- 预算与终止原因 -------------------------------------------------------


async def test_max_steps_ends_in_limit_reached() -> None:
    state = _state_with_user()
    provider = FakeProvider([tool_step(_call()) for _ in range(5)])

    result = await _loop(provider).run(state, RunLimits(max_steps=2))

    assert result.termination is RunTermination.MAX_STEPS
    assert result.status is RunStatus.LIMIT_REACHED
    assert state.status is RunStatus.LIMIT_REACHED
    assert result.steps == 2
    assert provider.call_count == 2


async def test_max_tool_calls_skips_remaining_but_keeps_pairing() -> None:
    state = _state_with_user()
    calls = [_call(f"call_{index}") for index in range(3)]
    provider = FakeProvider([tool_step(*calls), text_step("不该走到这里")])

    result = await _loop(provider).run(state, RunLimits(max_steps=3, max_tool_calls=2))

    assert result.termination is RunTermination.MAX_TOOL_CALLS
    assert result.tool_calls == 2

    tool_messages = [message for message in state.messages if message.role == "tool"]
    assert [message.tool_call_id for message in tool_messages] == ["call_0", "call_1", "call_2"]
    assert "未执行" in tool_messages[2].content
    assert tool_messages[2].metadata["status"] == ToolResultStatus.CANCELLED.value


async def test_deadline_ends_in_limit_reached() -> None:
    state = _state_with_user()
    provider = FakeProvider([tool_step(_call()), text_step("too late")])
    clock = _AdvancingClock(timedelta(seconds=4))

    result = await _loop(provider, now=clock).run(
        state, RunLimits(max_steps=5, deadline_seconds=10)
    )

    assert result.termination is RunTermination.DEADLINE
    assert state.status is RunStatus.LIMIT_REACHED


async def test_cancel_token_ends_in_cancelled() -> None:
    state = _state_with_user()
    token = CancelToken()
    token.set()

    result = await _loop(FakeProvider([text_step("never")]), cancel_token=token).run(
        state, RunLimits(max_steps=5)
    )

    assert result.termination is RunTermination.CANCELLED
    assert state.status is RunStatus.CANCELLED


async def test_task_cancellation_propagates_and_marks_cancelled() -> None:
    state = _state_with_user()
    guard = InMemoryConversationGuard()
    loop = _loop(FakeProvider([_slow_step(5.0)]), guard=guard)

    task = asyncio.create_task(loop.run(state, RunLimits(max_steps=5)))
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert state.status is RunStatus.CANCELLED
    assert guard.active_holder(state.conversation_id) is None


# ---- 失败路径 -------------------------------------------------------------


async def test_provider_error_fails_run() -> None:
    state = _state_with_user()
    provider = FakeProvider([fault_step(FaultKind.TIMEOUT)])

    result = await _loop(provider).run(state, RunLimits(max_steps=5))

    assert result.termination is RunTermination.FAILED
    assert result.error_code is ErrorCode.TIMEOUT
    assert state.status is RunStatus.FAILED


async def test_tool_result_survives_a_later_provider_failure() -> None:
    state = _state_with_user()
    provider = FakeProvider([tool_step(_call()), fault_step(FaultKind.FATAL)])

    result = await _loop(provider).run(state, RunLimits(max_steps=5))

    assert result.termination is RunTermination.FAILED
    assert result.tool_calls == 1
    tool_messages = [message for message in state.messages if message.role == "tool"]
    assert len(tool_messages) == 1


async def test_tool_failure_does_not_stop_the_loop() -> None:
    state = _state_with_user()
    provider = FakeProvider([tool_step(_call()), text_step("工具失败了，我用别的办法")])
    registry = _registry(_RecordingTool(fail=True))

    result = await _loop(provider, registry=registry).run(state, RunLimits(max_steps=5))

    assert result.termination is RunTermination.FINAL_ANSWER
    tool_message = next(message for message in state.messages if message.role == "tool")
    assert '"code": "execution_failed"' in tool_message.content


async def test_unknown_tool_does_not_stop_the_loop() -> None:
    state = _state_with_user()
    provider = FakeProvider([tool_step(_call(name="nope")), text_step("换个工具")])

    result = await _loop(provider).run(state, RunLimits(max_steps=5))

    assert result.termination is RunTermination.FINAL_ANSWER
    tool_message = next(message for message in state.messages if message.role == "tool")
    assert "tool_not_found" in tool_message.content


# ---- 生命周期 -------------------------------------------------------------


async def test_terminal_state_cannot_be_run_again() -> None:
    state = make_state(RunStatus.COMPLETED)

    with pytest.raises(RunNotActiveError):
        await _loop(FakeProvider([text_step("x")])).run(state, RunLimits(max_steps=1))


async def test_waiting_approval_state_cannot_be_run() -> None:
    state = make_state(RunStatus.WAITING_APPROVAL)

    with pytest.raises(RunNotActiveError):
        await _loop(FakeProvider([text_step("x")])).run(state, RunLimits(max_steps=1))


async def test_guard_is_released_after_success() -> None:
    guard = InMemoryConversationGuard()
    state = _state_with_user()

    await _loop(FakeProvider([text_step("ok")]), guard=guard).run(state, RunLimits(max_steps=2))

    assert guard.active_holder(state.conversation_id) is None


async def test_guard_is_released_after_failure() -> None:
    guard = InMemoryConversationGuard()
    state = _state_with_user()

    await _loop(FakeProvider([fault_step(FaultKind.FATAL)]), guard=guard).run(
        state, RunLimits(max_steps=2)
    )

    assert guard.active_holder(state.conversation_id) is None


async def test_second_run_on_same_conversation_is_rejected() -> None:
    guard = InMemoryConversationGuard()
    state = _state_with_user()
    await guard.acquire(state.conversation_id, "other_holder")

    with pytest.raises(ConversationBusyError):
        await _loop(FakeProvider([text_step("x")]), guard=guard).run(state, RunLimits(max_steps=1))


async def test_different_conversations_run_concurrently() -> None:
    guard = InMemoryConversationGuard()
    first = _state_with_user("一")
    second = _state_with_user("二")

    results = await asyncio.gather(
        _loop(FakeProvider([text_step("A")]), guard=guard).run(first, RunLimits(max_steps=2)),
        _loop(FakeProvider([text_step("B")]), guard=guard).run(second, RunLimits(max_steps=2)),
    )

    assert {result.text for result in results} == {"A", "B"}


# ---- 事件 -----------------------------------------------------------------


async def test_event_order_records_intent_before_result() -> None:
    events = InMemoryEventSink()
    state = _state_with_user()

    await _loop(FakeProvider([tool_step(_call()), text_step("ok")]), events=events).run(
        state, RunLimits(max_steps=5)
    )

    types = events.types()
    assert types[0] is EventType.RUN_STARTED
    assert types[-1] is EventType.RUN_COMPLETED
    assert types.index(EventType.MODEL_REQUESTED) < types.index(EventType.MODEL_RESPONDED)
    assert types.index(EventType.TOOL_PROPOSED) < types.index(EventType.TOOL_COMPLETED)
    assert types.index(EventType.STEP_STARTED) < types.index(EventType.MODEL_REQUESTED)


async def test_limit_reached_emits_dedicated_event() -> None:
    events = InMemoryEventSink()
    state = _state_with_user()

    await _loop(FakeProvider([tool_step(_call()) for _ in range(3)]), events=events).run(
        state, RunLimits(max_steps=1)
    )

    assert events.types()[-1] is EventType.RUN_LIMIT_REACHED


async def test_event_sink_failure_does_not_break_run() -> None:
    class _BrokenSink:
        def emit(self, event: RuntimeEvent) -> None:
            raise RuntimeError("tracing backend down")

    state = _state_with_user()
    result = await _loop(FakeProvider([text_step("ok")]), events=_BrokenSink()).run(
        state, RunLimits(max_steps=2)
    )

    assert result.termination is RunTermination.FINAL_ANSWER


async def test_tool_events_carry_tool_call_id() -> None:
    events = InMemoryEventSink()
    state = _state_with_user()

    await _loop(FakeProvider([tool_step(_call()), text_step("ok")]), events=events).run(
        state, RunLimits(max_steps=5)
    )

    proposed = events.of_type(EventType.TOOL_PROPOSED)[0]
    completed = events.of_type(EventType.TOOL_COMPLETED)[0]
    assert proposed.tool_call_id == CALL_ID
    assert completed.tool_call_id == CALL_ID
    assert completed.status == "success"
