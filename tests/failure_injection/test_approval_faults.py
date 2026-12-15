"""故障注入：审批前 / 中 / 后三处边界（M2-T7，ADR-0006）。

每个用例只注入一个故障，断言系统"按契约失败"而不是崩溃、放行或留悬空调用。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from reliable_agent.application.agent_loop import DefaultAgentLoop
from reliable_agent.application.approvers import ScriptedApprover
from reliable_agent.application.conversation_guard import InMemoryConversationGuard
from reliable_agent.application.event_sinks import InMemoryEventSink
from reliable_agent.application.policy import StaticRiskPolicy
from reliable_agent.application.tool_registry import InMemoryToolRegistry
from reliable_agent.domain.approval import ApprovalDecision, ApprovalRequest
from reliable_agent.domain.context import PolicyContext, ToolContext
from reliable_agent.domain.errors import ErrorCode
from reliable_agent.domain.events import EventType, RuntimeEvent
from reliable_agent.domain.messages import ToolCall
from reliable_agent.domain.policy import PolicyResult
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.state import ConversationState, RunLimits, RunStatus, RunTermination
from reliable_agent.domain.tools import ToolResult
from reliable_agent.infrastructure.providers.fake import (
    FakeProvider,
    FaultKind,
    fault_step,
    text_step,
    tool_step,
)
from tests.factories import make_message, make_state

CALL_ID = "call_medium"


class _MediumTool:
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

    def __init__(self, *, crash: bool = False) -> None:
        self.calls = 0
        self._crash = crash

    async def execute(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls += 1
        if self._crash:
            raise RuntimeError("磁盘满了")
        return ToolResult.success(ctx.tool_call_id, output={"ok": True})


class _ExplodingPolicy:
    async def evaluate(self, call: ToolCall, ctx: PolicyContext) -> PolicyResult:
        raise RuntimeError("policy 配置损坏")


def _status_of(state: ConversationState) -> RunStatus:
    """通过函数读状态，避免 mypy 把后续的原地状态变更当作不可能的分支。"""
    return state.status


def _state() -> ConversationState:
    state = make_state(RunStatus.CREATED)
    state.append_message(make_message(content="写一下"))
    return state


def _call() -> ToolCall:
    return ToolCall(id=CALL_ID, name="write_file", arguments={"path": "a.txt"})


def _loop(
    provider: FakeProvider,
    *,
    approver: Any = None,
    tool: _MediumTool | None = None,
    events: Any = None,
    guard: InMemoryConversationGuard | None = None,
    approval_timeout: float = 5.0,
) -> DefaultAgentLoop:
    registry = InMemoryToolRegistry(StaticRiskPolicy())
    registry.register(tool or _MediumTool())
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


# ---- 审批前 ---------------------------------------------------------------


async def test_provider_failure_before_approval_never_asks() -> None:
    approver = ScriptedApprover([ApprovalDecision.APPROVED])
    tool = _MediumTool()
    state = _state()

    result = await _loop(
        FakeProvider([fault_step(FaultKind.TIMEOUT)]), approver=approver, tool=tool
    ).run(state, RunLimits(max_steps=3))

    assert result.termination is RunTermination.FAILED
    assert result.error_code is ErrorCode.TIMEOUT
    assert state.status is RunStatus.FAILED
    assert approver.requests == []
    assert tool.calls == 0


async def test_policy_crash_before_approval_is_a_structured_error() -> None:
    tool = _MediumTool()
    approver = ScriptedApprover([ApprovalDecision.APPROVED])
    events = InMemoryEventSink()
    state = _state()
    registry = InMemoryToolRegistry(_ExplodingPolicy())
    registry.register(tool)
    loop = DefaultAgentLoop(
        provider=FakeProvider([tool_step(_call()), text_step("换个办法")]),
        tools=registry,
        guard=InMemoryConversationGuard(),
        workspace_root=Path("/tmp"),
        model="test-model",
        events=events,
        approver=approver,
    )

    result = await loop.run(state, RunLimits(max_steps=3))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert tool.calls == 0
    assert approver.requests == []
    tool_message = next(m for m in state.messages if m.role == "tool")
    assert "internal_error" in tool_message.content
    # 策略炸了也不能留下"已提出"的单边事件：发出提案后必须有关闭记录。
    assert events.of_type(EventType.TOOL_PROPOSED)
    assert events.of_type(EventType.TOOL_COMPLETED)


# ---- 审批中 ---------------------------------------------------------------


async def test_approver_crash_during_wait_is_denied() -> None:
    class _BrokenApprover:
        async def request(self, request: ApprovalRequest) -> ApprovalDecision:
            raise RuntimeError("UI 崩了")

    tool = _MediumTool()
    state = _state()
    result = await _loop(
        FakeProvider([tool_step(_call()), text_step("ok")]), approver=_BrokenApprover(), tool=tool
    ).run(state, RunLimits(max_steps=3))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert tool.calls == 0
    tool_message = next(m for m in state.messages if m.role == "tool")
    assert "approver_error" in tool_message.content


async def test_approver_timeout_during_wait_is_denied() -> None:
    tool = _MediumTool()
    approver = ScriptedApprover([ApprovalDecision.APPROVED], delay_seconds=1.0)
    state = _state()
    result = await _loop(
        FakeProvider([tool_step(_call()), text_step("ok")]),
        approver=approver,
        tool=tool,
        approval_timeout=0.05,
    ).run(state, RunLimits(max_steps=3))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert tool.calls == 0
    assert "approval_timeout" in next(m for m in state.messages if m.role == "tool").content


async def test_cancellation_during_wait_releases_guard() -> None:
    guard = InMemoryConversationGuard()
    tool = _MediumTool()
    state = _state()

    class _BlockingApprover:
        async def request(self, request: ApprovalRequest) -> ApprovalDecision:
            await asyncio.sleep(10)
            return ApprovalDecision.APPROVED

    loop = _loop(
        FakeProvider([tool_step(_call()), text_step("ok")]),
        approver=_BlockingApprover(),
        tool=tool,
        guard=guard,
    )
    task = asyncio.create_task(loop.run(state, RunLimits(max_steps=3)))
    await asyncio.sleep(0.05)
    assert _status_of(state) is RunStatus.WAITING_APPROVAL
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert _status_of(state) is RunStatus.CANCELLED
    assert tool.calls == 0
    assert guard.active_holder(state.conversation_id) is None


# ---- 审批后 ---------------------------------------------------------------


async def test_tool_crash_after_approval_is_a_structured_error() -> None:
    tool = _MediumTool(crash=True)
    approver = ScriptedApprover([ApprovalDecision.APPROVED])
    state = _state()
    result = await _loop(
        FakeProvider([tool_step(_call()), text_step("那换个办法")]),
        approver=approver,
        tool=tool,
    ).run(state, RunLimits(max_steps=3))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert tool.calls == 1  # 有副作用的工具不重试
    assert len(approver.requests) == 1
    tool_message = next(m for m in state.messages if m.role == "tool")
    assert "internal_error" in tool_message.content


async def test_event_sink_failure_during_approval_does_not_change_decision() -> None:
    class _BrokenSink:
        def emit(self, event: RuntimeEvent) -> None:
            raise RuntimeError("tracing down")

    tool = _MediumTool()
    approver = ScriptedApprover([ApprovalDecision.APPROVED])
    state = _state()
    result = await _loop(
        FakeProvider([tool_step(_call()), text_step("ok")]),
        approver=approver,
        tool=tool,
        events=_BrokenSink(),
    ).run(state, RunLimits(max_steps=3))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert tool.calls == 1
    assert len(approver.requests) == 1
