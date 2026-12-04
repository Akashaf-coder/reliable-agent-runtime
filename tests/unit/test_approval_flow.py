"""循环里的审批流程（ADR-0006 §1、§4、§5）。"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from reliable_agent.application.agent_loop import DefaultAgentLoop
from reliable_agent.application.approvers import DenyAllApprover, ScriptedApprover
from reliable_agent.application.conversation_guard import InMemoryConversationGuard
from reliable_agent.application.event_sinks import InMemoryEventSink
from reliable_agent.application.policy import StaticRiskPolicy
from reliable_agent.application.tool_registry import InMemoryToolRegistry
from reliable_agent.domain.approval import ApprovalDecision, ApprovalRequest
from reliable_agent.domain.context import ToolContext
from reliable_agent.domain.events import EventType
from reliable_agent.domain.messages import ToolCall
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.state import ConversationState, RunLimits, RunStatus, RunTermination
from reliable_agent.domain.tools import ToolResult
from reliable_agent.infrastructure.providers.fake import FakeProvider, text_step, tool_step
from tests.factories import make_message, make_state

CALL_ID = "call_write"


class _PersistentTool:
    """中风险、有本地副作用的工具：策略要求逐次审批。"""

    name = "write_file"
    description = "写文件"
    input_schema: Mapping[str, Any] = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
        "additionalProperties": False,
    }
    risk = Risk.MEDIUM
    side_effect = SideEffect.LOCAL_WRITE

    def __init__(self) -> None:
        self.calls: list[Mapping[str, Any]] = []

    async def execute(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls.append(arguments)
        return ToolResult.success(ctx.tool_call_id, output={"written": dict(arguments)})


class _ReadTool:
    name = "read_file"
    description = "读文件"
    input_schema: Mapping[str, Any] = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
        "additionalProperties": False,
    }
    risk = Risk.LOW
    side_effect = SideEffect.NONE

    async def execute(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        return ToolResult.success(ctx.tool_call_id, output={"content": "x"})


def _call(arguments: dict[str, Any] | None = None, *, call_id: str = CALL_ID) -> ToolCall:
    return ToolCall(id=call_id, name="write_file", arguments=arguments or {"path": "a.txt"})


def _state() -> ConversationState:
    state = make_state(RunStatus.CREATED)
    state.append_message(make_message(content="把结果写到 a.txt"))
    return state


def _loop(
    provider: FakeProvider,
    *,
    approver: Any = None,
    tool: Any = None,
    events: Any = None,
    guard: InMemoryConversationGuard | None = None,
    approval_timeout: float = 5.0,
) -> DefaultAgentLoop:
    registry = InMemoryToolRegistry(StaticRiskPolicy())
    registry.register(tool or _PersistentTool())
    registry.register(_ReadTool())
    return DefaultAgentLoop(
        provider=provider,
        tools=registry,
        guard=guard or InMemoryConversationGuard(),
        workspace_root=Path("/tmp"),
        model="test-model",
        events=events,
        approver=approver,
        approval_timeout_seconds=approval_timeout,
        monotonic=lambda: 0.0,
    )


# ---- 批准 -----------------------------------------------------------------


async def test_approved_call_executes_exactly_once() -> None:
    tool = _PersistentTool()
    approver = ScriptedApprover([ApprovalDecision.APPROVED])
    provider = FakeProvider([tool_step(_call()), text_step("写好了")])

    result = await _loop(provider, approver=approver, tool=tool).run(
        _state(), RunLimits(max_steps=4)
    )

    assert result.termination is RunTermination.FINAL_ANSWER
    assert len(tool.calls) == 1
    assert len(approver.requests) == 1
    assert approver.requests[0].tool_call_id == CALL_ID


async def test_approval_events_are_in_order() -> None:
    events = InMemoryEventSink()
    provider = FakeProvider([tool_step(_call()), text_step("ok")])

    await _loop(
        provider, approver=ScriptedApprover([ApprovalDecision.APPROVED]), events=events
    ).run(_state(), RunLimits(max_steps=4))

    types = events.types()
    requested = types.index(EventType.TOOL_APPROVAL_REQUESTED)
    approved = types.index(EventType.TOOL_APPROVED)
    completed = types.index(EventType.TOOL_COMPLETED)
    assert requested < approved < completed


async def test_state_is_waiting_while_asking() -> None:
    observed: list[RunStatus] = []
    state = _state()

    class _RecordingApprover:
        async def request(self, request: ApprovalRequest) -> ApprovalDecision:
            observed.append(state.status)
            return ApprovalDecision.APPROVED

    provider = FakeProvider([tool_step(_call()), text_step("ok")])
    await _loop(provider, approver=_RecordingApprover()).run(state, RunLimits(max_steps=4))

    assert observed == [RunStatus.WAITING_APPROVAL]
    assert state.status is RunStatus.COMPLETED


# ---- 拒绝 -----------------------------------------------------------------


async def test_denied_call_is_not_executed_and_loop_continues() -> None:
    tool = _PersistentTool()
    approver = ScriptedApprover([ApprovalDecision.DENIED])
    provider = FakeProvider([tool_step(_call()), text_step("那我换个办法")])
    state = _state()

    result = await _loop(provider, approver=approver, tool=tool).run(state, RunLimits(max_steps=4))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert tool.calls == []
    tool_message = next(m for m in state.messages if m.role == "tool")
    assert "permission_denied" in tool_message.content
    assert "人工拒绝" in tool_message.content


async def test_denied_message_carries_reason() -> None:
    state = _state()
    provider = FakeProvider([tool_step(_call()), text_step("ok")])

    await _loop(provider, approver=ScriptedApprover([ApprovalDecision.DENIED])).run(
        state, RunLimits(max_steps=4)
    )

    tool_message = next(m for m in state.messages if m.role == "tool")
    assert '"reason": "approval_denied"' in tool_message.content


async def test_no_approver_means_denied() -> None:
    tool = _PersistentTool()
    provider = FakeProvider([tool_step(_call()), text_step("ok")])
    state = _state()

    await _loop(provider, approver=None, tool=tool).run(state, RunLimits(max_steps=4))

    assert tool.calls == []
    tool_message = next(m for m in state.messages if m.role == "tool")
    assert "no_approver" in tool_message.content


async def test_deny_all_approver() -> None:
    tool = _PersistentTool()
    provider = FakeProvider([tool_step(_call()), text_step("ok")])

    await _loop(provider, approver=DenyAllApprover(), tool=tool).run(
        _state(), RunLimits(max_steps=4)
    )

    assert tool.calls == []


# ---- 超时与异常 -----------------------------------------------------------


async def test_approval_timeout_is_treated_as_denial() -> None:
    tool = _PersistentTool()
    approver = ScriptedApprover([ApprovalDecision.APPROVED], delay_seconds=1.0)
    provider = FakeProvider([tool_step(_call()), text_step("ok")])
    state = _state()

    result = await _loop(provider, approver=approver, tool=tool, approval_timeout=0.05).run(
        state, RunLimits(max_steps=4)
    )

    assert result.termination is RunTermination.FINAL_ANSWER
    assert tool.calls == []
    tool_message = next(m for m in state.messages if m.role == "tool")
    assert "approval_timeout" in tool_message.content
    assert "超时" in tool_message.content


async def test_approver_crash_is_treated_as_denial() -> None:
    tool = _PersistentTool()

    class _BrokenApprover:
        async def request(self, request: ApprovalRequest) -> ApprovalDecision:
            raise RuntimeError("UI 崩了")

    provider = FakeProvider([tool_step(_call()), text_step("ok")])
    state = _state()

    result = await _loop(provider, approver=_BrokenApprover(), tool=tool).run(
        state, RunLimits(max_steps=4)
    )

    assert tool.calls == []
    assert result.termination is RunTermination.FINAL_ANSWER
    tool_message = next(m for m in state.messages if m.role == "tool")
    assert "approver_error" in tool_message.content


# ---- 取消 -----------------------------------------------------------------


async def test_cancellation_while_waiting_marks_run_cancelled() -> None:
    guard = InMemoryConversationGuard()
    state = _state()
    tool = _PersistentTool()

    class _BlockingApprover:
        async def request(self, request: ApprovalRequest) -> ApprovalDecision:
            await asyncio.sleep(10)
            return ApprovalDecision.APPROVED

    provider = FakeProvider([tool_step(_call()), text_step("ok")])
    loop = _loop(provider, approver=_BlockingApprover(), tool=tool, guard=guard)

    task = asyncio.create_task(loop.run(state, RunLimits(max_steps=4)))
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert state.status is RunStatus.CANCELLED
    assert tool.calls == []
    assert guard.active_holder(state.conversation_id) is None


# ---- 多个调用 -------------------------------------------------------------


async def test_multiple_approvals_are_asked_sequentially() -> None:
    calls = [_call({"path": "a.txt"}, call_id="call_a"), _call({"path": "b.txt"}, call_id="call_b")]
    approver = ScriptedApprover([ApprovalDecision.DENIED, ApprovalDecision.APPROVED])
    provider = FakeProvider([tool_step(*calls), text_step("ok")])
    tool = _PersistentTool()
    state = _state()

    await _loop(provider, approver=approver, tool=tool).run(state, RunLimits(max_steps=4))

    assert [request.tool_call_id for request in approver.requests] == ["call_a", "call_b"]
    assert tool.calls == [{"path": "b.txt"}]

    tool_messages = [m for m in state.messages if m.role == "tool"]
    assert [m.tool_call_id for m in tool_messages] == ["call_a", "call_b"]
    assert "permission_denied" in tool_messages[0].content
    assert "success" in tool_messages[1].content


# ---- 审计与免审批路径 -----------------------------------------------------


async def test_events_never_contain_raw_arguments() -> None:
    events = InMemoryEventSink()
    provider = FakeProvider([tool_step(_call({"path": "top-secret-value"})), text_step("ok")])

    await _loop(
        provider, approver=ScriptedApprover([ApprovalDecision.APPROVED]), events=events
    ).run(_state(), RunLimits(max_steps=4))

    approval_events = [
        event
        for event in events.events
        if event.event_type
        in (EventType.TOOL_APPROVAL_REQUESTED, EventType.TOOL_APPROVED, EventType.TOOL_DENIED)
    ]
    assert approval_events
    for event in approval_events:
        assert "top-secret-value" not in str(dict(event.attributes))
        assert event.attributes["digest_prefix"]


async def test_low_risk_tool_skips_approval_entirely() -> None:
    approver = ScriptedApprover([ApprovalDecision.DENIED])
    read_call = ToolCall(id="call_read", name="read_file", arguments={"path": "a.txt"})
    provider = FakeProvider([tool_step(read_call), text_step("ok")])
    state = _state()

    await _loop(provider, approver=approver).run(state, RunLimits(max_steps=4))

    assert approver.requests == []
    tool_message = next(m for m in state.messages if m.role == "tool")
    assert "success" in tool_message.content
