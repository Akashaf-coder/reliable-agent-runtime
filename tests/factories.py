"""测试用构造器。

只提供"合法最小对象"，让每个测试把注意力放在它真正要断言的不变量上；
故意保持参数显式，避免测试里出现隐式默认值带来的耦合。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from reliable_agent.domain.context import (
    Approval,
    CancelToken,
    PolicyContext,
    ToolContext,
    ToolRuntimeConfig,
)
from reliable_agent.domain.digest import stable_digest
from reliable_agent.domain.errors import ErrorCode, ToolError
from reliable_agent.domain.events import EventType, RuntimeEvent
from reliable_agent.domain.ids import new_id, to_iso, utc_now
from reliable_agent.domain.messages import Message, ToolCall
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.state import ConversationState, RunLimits, RunStatus


def make_message(
    role: str = "user",
    content: str = "hello",
    *,
    tool_call_id: str | None = None,
    occurred_at: datetime | None = None,
) -> Message:
    return Message(
        id=new_id("msg"),
        role=role,  # type: ignore[arg-type]  # 故意允许构造非法 role 以测试校验
        content=content,
        created_at=to_iso(occurred_at or utc_now()),
        tool_call_id=tool_call_id,
    )


def make_tool_call(
    name: str = "read_file",
    arguments: Mapping[str, Any] | None = None,
    *,
    call_id: str | None = None,
) -> ToolCall:
    return ToolCall(
        id=call_id or new_id("call"),
        name=name,
        arguments=dict(arguments or {"path": "a.py"}),
    )


def make_tool_error(
    code: ErrorCode = ErrorCode.EXECUTION_FAILED,
    message: str = "boom",
) -> ToolError:
    return ToolError.of(code, message)


def make_event(
    event_type: EventType = EventType.RUN_STARTED,
    *,
    run_id: str = "run_test",
    error_code: ErrorCode | None = None,
    duration_ms: int | None = None,
) -> RuntimeEvent:
    return RuntimeEvent(
        event_id=new_id("evt"),
        event_type=event_type,
        timestamp=to_iso(utc_now()),
        run_id=run_id,
        error_code=error_code,
        duration_ms=duration_ms,
    )


def make_state(
    status: RunStatus = RunStatus.CREATED,
    *,
    conversation_id: str = "conv_test",
    run_id: str = "run_test",
) -> ConversationState:
    """按合法路径把状态推进到目标状态，避免测试直接赋 `status`。"""
    state = ConversationState(conversation_id=conversation_id, run_id=run_id)
    if status is RunStatus.CREATED:
        return state
    if status is RunStatus.CANCELLED:
        state.cancel()
        return state
    state.start()
    if status is RunStatus.RUNNING:
        return state
    if status is RunStatus.WAITING_APPROVAL:
        state.wait_for_approval("approval_test")
        return state
    if status is RunStatus.COMPLETED:
        state.complete()
        return state
    if status is RunStatus.LIMIT_REACHED:
        state.reach_limit("max_steps")
        return state
    if status is RunStatus.FAILED:
        state.fail()
        return state
    raise AssertionError(f"未覆盖的状态: {status}")


def make_tool_context(workspace: Path, *, deadline_at: datetime | None = None) -> ToolContext:
    return ToolContext(
        run_id="run_test",
        conversation_id="conv_test",
        step=1,
        tool_call_id="call_test",
        workspace_root=workspace,
        read_roots=(workspace,),
        write_roots=(workspace,),
        cancel_token=CancelToken(),
        config=ToolRuntimeConfig(default_timeout_seconds=5.0, max_output_bytes=1024),
        deadline_at=deadline_at,
    )


def make_policy_context(
    workspace: Path,
    *,
    args: Mapping[str, Any] | None = None,
    grants: tuple[Approval, ...] = (),
    sandbox_available: bool = False,
) -> PolicyContext:
    normalized = dict(args or {"path": "a.py"})
    return PolicyContext(
        run_id="run_test",
        step=1,
        workspace_root=workspace,
        declared_risk=Risk.LOW,
        declared_side_effect=SideEffect.NONE,
        normalized_args=normalized,
        args_digest=stable_digest(normalized),
        sandbox_available=sandbox_available,
        grants=grants,
    )


def make_approval(
    *,
    tool_call_id: str = "call_test",
    args: Mapping[str, Any] | None = None,
) -> Approval:
    return Approval(
        approval_id=new_id("appr"),
        run_id="run_test",
        tool_call_id=tool_call_id,
        args_digest=stable_digest(dict(args or {"path": "a.py"})),
        scope="once",
        granted_at=to_iso(datetime(2026, 11, 11, 6, 0, tzinfo=UTC)),
    )


def make_limits(max_steps: int = 8) -> RunLimits:
    return RunLimits(max_steps=max_steps, deadline_seconds=60.0, max_tool_calls=10)
