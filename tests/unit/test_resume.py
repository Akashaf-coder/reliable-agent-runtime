"""M4-T6：resume 算法与未知副作用处理（ADR-0008 §5）。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from reliable_agent.application.agent_loop import DefaultAgentLoop
from reliable_agent.application.approvers import ScriptedApprover
from reliable_agent.application.policy import StaticRiskPolicy
from reliable_agent.application.resume import resume_conversation
from reliable_agent.application.tool_registry import InMemoryToolRegistry
from reliable_agent.domain.approval import Approval, ApprovalDecision
from reliable_agent.domain.context import ToolCallRecord, ToolContext
from reliable_agent.domain.digest import stable_digest
from reliable_agent.domain.errors import (
    ManualInterventionRequired,
    PersistenceError,
)
from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.domain.messages import Message
from reliable_agent.domain.persistence import ClaimOutcome
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.state import (
    ConversationBusyError,
    ConversationState,
    RunLimits,
    RunNotActiveError,
    RunStatus,
    RunTermination,
    ToolCallState,
)
from reliable_agent.domain.tools import ToolResult
from reliable_agent.infrastructure.persistence import (
    SqliteConversationGuard,
    SqlitePersistence,
)
from reliable_agent.infrastructure.providers.fake import FakeProvider, text_step

CONV = "conv_1"
RUN = "run_1"
OLD = "crashed:999:dead"


class _EchoTool:
    name = "echo_tool"
    description = "回显"
    input_schema: Mapping[str, Any] = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "additionalProperties": False,
    }
    risk = Risk.LOW
    side_effect = SideEffect.NONE

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def execute(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls.append(dict(arguments))
        return ToolResult.success(ctx.tool_call_id, output={"echo": arguments.get("path", "")})


class _WriteTool(_EchoTool):
    name = "write_tool"
    risk = Risk.LOW
    side_effect = SideEffect.LOCAL_WRITE


class _MediumTool(_EchoTool):
    name = "medium_tool"
    risk = Risk.MEDIUM
    side_effect = SideEffect.NONE


def _registry(*tools: _EchoTool) -> InMemoryToolRegistry:
    registry = InMemoryToolRegistry(StaticRiskPolicy())
    for tool in tools or (_EchoTool(),):
        registry.register(tool)
    return registry


def _approval(
    call_id: str, args: Mapping[str, Any], *, approval_id: str = "appr_saved"
) -> Approval:
    return Approval(
        approval_id=approval_id,
        run_id=RUN,
        tool_call_id=call_id,
        args_digest=stable_digest(dict(args)),
        scope="once",
        granted_at=to_iso(utc_now()),
    )


def _record(call_id: str, name: str, args: Mapping[str, Any]) -> ToolCallRecord:
    now = to_iso(utc_now())
    return ToolCallRecord(
        call_id=call_id,
        run_id=RUN,
        tool_name=name,
        args_digest=stable_digest(dict(args)),
        state=ToolCallState.CLAIMED,
        created_at=now,
        updated_at=now,
    )


def _assistant_call_message(
    call_id: str, name: str, args: Mapping[str, Any], *, message_id: str = "msga"
) -> Message:
    return Message(
        id=message_id,
        role="assistant",
        content="",
        created_at=to_iso(utc_now()),
        metadata={"tool_calls": [{"id": call_id, "name": name, "arguments": dict(args)}]},
    )


def _user_message(content: str = "问题", *, message_id: str = "msgu") -> Message:
    return Message(
        id=message_id,
        role="user",
        content=content,
        created_at=to_iso(utc_now()),
    )


def _running_state(messages: list[Message]) -> ConversationState:
    state = ConversationState(conversation_id=CONV, run_id=RUN)
    state.start()
    state.begin_step()
    for message in messages:
        state.append_message(message)
    return state


def _pending_state(call_id: str, name: str, args: Mapping[str, Any]) -> ConversationState:
    return _running_state([_user_message(), _assistant_call_message(call_id, name, args)])


async def _open(tmp_path: Path, *, pid_alive: Any = None) -> SqlitePersistence:
    persistence = SqlitePersistence(
        tmp_path / "state.db",
        pid_alive=pid_alive if pid_alive is not None else (lambda pid: False),
    )
    await persistence.initialize()
    return persistence


async def _capture(persistence: SqlitePersistence, state: ConversationState) -> str:
    """把 state 以旧租约写入库并**不释放**，模拟持有进程崩溃。"""
    await persistence.acquire_lease(CONV, OLD, ttl_seconds=300)
    state.version = await persistence.commit(state, state.version, [], holder=OLD)
    return OLD


def _loop(
    tmp_path: Path,
    persistence: SqlitePersistence,
    provider: FakeProvider,
    registry: InMemoryToolRegistry,
    approver: Any = None,
) -> DefaultAgentLoop:
    return DefaultAgentLoop(
        provider=provider,
        tools=registry,
        guard=SqliteConversationGuard(persistence),
        workspace_root=tmp_path,
        model="test-model",
        approver=approver,
        persistence=persistence,
    )


def _limits() -> RunLimits:
    return RunLimits(max_steps=4, deadline_seconds=30)


def _events(path: Path) -> list[sqlite3.Row]:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        return list(connection.execute("SELECT * FROM event ORDER BY seq").fetchall())
    finally:
        connection.close()


def _event_types(path: Path) -> list[str]:
    return [str(row["event_type"]) for row in _events(path)]


async def test_missing_conversation_and_terminal_state_cannot_resume(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    registry = _registry()

    with pytest.raises(PersistenceError, match="会话不存在"):
        await resume_conversation(
            persistence,
            "conv_missing",
            loop=_loop(tmp_path, persistence, FakeProvider([]), registry),
            limits=_limits(),
        )

    state = _pending_state("call_1", "echo_tool", {"path": "a"})
    state.complete("done")
    await _capture(persistence, state)
    with pytest.raises(RunNotActiveError):
        await resume_conversation(
            persistence,
            CONV,
            loop=_loop(tmp_path, persistence, FakeProvider([]), registry),
            limits=_limits(),
        )


async def test_resume_running_state_records_run_resumed_and_continues(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    state = _running_state([_user_message()])
    await _capture(persistence, state)
    provider = FakeProvider([text_step("resumed answer")])
    registry = _registry()
    loop = _loop(tmp_path, persistence, provider, registry)

    outcome = await resume_conversation(persistence, CONV, loop=loop, limits=_limits())

    assert outcome.manual_intervention_required is False
    assert outcome.result is not None
    assert outcome.result.termination is RunTermination.FINAL_ANSWER
    assert outcome.result.text == "resumed answer"
    assert len(provider.requests) == 1
    loaded = await persistence.load(CONV)
    assert loaded is not None
    assert loaded.status is RunStatus.COMPLETED
    assert await persistence.lease_holder(CONV) is None

    events = _events(tmp_path / "state.db")
    resumed = [row for row in events if row["event_type"] == "run.resumed"]
    assert len(resumed) == 1
    attributes = json.loads(resumed[0]["attributes_json"])
    assert attributes["old_holder"] == OLD
    assert "run.started" not in [row["event_type"] for row in events]


async def test_unclaimed_pending_call_is_executed_then_model_continues(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    state = _pending_state("call_none", "echo_tool", {"path": "x"})
    await _capture(persistence, state)
    tool = _EchoTool()
    registry = _registry(tool)
    provider = FakeProvider([text_step("after pending")])
    loop = _loop(tmp_path, persistence, provider, registry)

    outcome = await resume_conversation(persistence, CONV, loop=loop, limits=_limits())

    assert outcome.result is not None
    assert outcome.result.termination is RunTermination.FINAL_ANSWER
    assert tool.calls == [{"path": "x"}]
    loaded = await persistence.load(CONV)
    assert loaded is not None
    assert [m.role for m in loaded.messages] == ["user", "assistant", "tool", "assistant"]
    tool_message = loaded.messages[2]
    assert tool_message.tool_call_id == "call_none"
    assert tool_message.metadata["status"] == "success"
    claim = await persistence.lookup_claim("call_none")
    assert claim is not None and claim.outcome is ClaimOutcome.ALREADY_SUCCEEDED
    assert claim.record.attempts == 0
    assert len(provider.requests) == 1
    assert "run.resumed" in _event_types(tmp_path / "state.db")


async def test_terminal_claim_result_is_reused_without_reexecution(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    state = _pending_state("call_done", "echo_tool", {"path": "done"})
    await _capture(persistence, state)
    claim = await persistence.claim_tool_call(
        _record("call_done", "echo_tool", {"path": "done"}), holder=OLD
    )
    assert claim.outcome is ClaimOutcome.CLAIMED
    await persistence.complete_tool_call(
        "call_done",
        ToolResult.success("call_done", output={"cached": "yes"}),
        holder=OLD,
    )
    tool = _EchoTool()
    registry = _registry(tool)
    provider = FakeProvider([text_step("used cache")])
    loop = _loop(tmp_path, persistence, provider, registry)

    outcome = await resume_conversation(persistence, CONV, loop=loop, limits=_limits())

    assert outcome.result is not None and outcome.result.termination is RunTermination.FINAL_ANSWER
    assert tool.calls == []
    loaded = await persistence.load(CONV)
    assert loaded is not None
    tool_message = next(m for m in loaded.messages if m.role == "tool")
    assert "cached" in tool_message.content
    row = await persistence.lookup_claim("call_done")
    assert row is not None and row.outcome is ClaimOutcome.ALREADY_SUCCEEDED
    assert row.record.attempts == 0
    assert len(provider.requests) == 1


async def test_claimed_read_only_call_is_reclaimed_and_retried(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    state = _pending_state("call_retry", "echo_tool", {"path": "retry"})
    await _capture(persistence, state)
    await persistence.claim_tool_call(
        _record("call_retry", "echo_tool", {"path": "retry"}), holder=OLD
    )
    connection = sqlite3.connect(tmp_path / "state.db")
    connection.execute("UPDATE tool_call SET state = 'RUNNING' WHERE call_id = 'call_retry'")
    connection.commit()
    connection.close()
    tool = _EchoTool()
    registry = _registry(tool)
    provider = FakeProvider([text_step("retried")])
    loop = _loop(tmp_path, persistence, provider, registry)

    outcome = await resume_conversation(persistence, CONV, loop=loop, limits=_limits())

    assert outcome.manual_intervention_required is False
    assert outcome.result is not None and outcome.result.text == "retried"
    assert tool.calls == [{"path": "retry"}]
    claim = await persistence.lookup_claim("call_retry")
    assert claim is not None and claim.outcome is ClaimOutcome.ALREADY_SUCCEEDED
    assert claim.record.attempts == 1


async def test_claimed_side_effect_call_goes_manual_and_is_never_replayed(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    state = _pending_state("call_write", "write_tool", {"path": "w"})
    await _capture(persistence, state)
    await persistence.claim_tool_call(
        _record("call_write", "write_tool", {"path": "w"}), holder=OLD
    )
    tool = _WriteTool()
    registry = _registry(tool)
    provider = FakeProvider([text_step("must not be called")])
    loop = _loop(tmp_path, persistence, provider, registry)

    outcome = await resume_conversation(persistence, CONV, loop=loop, limits=_limits())

    assert outcome.manual_intervention_required is True
    assert outcome.result is None
    assert outcome.unknown_outcome_call_ids == ("call_write",)
    assert tool.calls == []
    assert not provider.requests  # 没有调用模型
    assert outcome.state.status is RunStatus.WAITING_APPROVAL
    assert outcome.state.pending_approval == "call_write"

    loaded = await persistence.load(CONV)
    assert loaded is not None
    assert loaded.status is RunStatus.WAITING_APPROVAL
    assert loaded.pending_approval == "call_write"
    assert loaded.messages[-1].role == "tool"
    assert loaded.messages[-1].metadata["status"] == "unknown_outcome"
    assert "结果未知" in loaded.messages[-1].content
    assert "不自动重放" in loaded.messages[-1].content
    claim = await persistence.lookup_claim("call_write")
    assert claim is not None and claim.outcome is ClaimOutcome.UNKNOWN_OUTCOME
    types = _event_types(tmp_path / "state.db")
    assert "tool.unknown_outcome" in types
    assert "run.completed" not in types

    # 再 resume 仍是人工处理：不重放、不再追加重复 tool 消息、不调用模型
    again = await resume_conversation(persistence, CONV, loop=loop, limits=_limits())
    assert again.manual_intervention_required is True
    assert again.result is None
    assert again.unknown_outcome_call_ids == ("call_write",)
    assert tool.calls == []
    assert not provider.requests
    reloaded = await persistence.load(CONV)
    assert reloaded is not None
    assert len(reloaded.messages) == len(loaded.messages)
    assert reloaded.pending_approval == "call_write"


async def test_waiting_approval_resume_re_enters_approval_flow(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    state = _pending_state("call_med", "medium_tool", {"path": "a"})
    state.wait_for_approval("appr_old")
    await _capture(persistence, state)
    tool = _MediumTool()
    registry = _registry(tool)
    provider = FakeProvider([text_step("approved after resume")])
    approver = ScriptedApprover([ApprovalDecision.APPROVED])
    loop = _loop(tmp_path, persistence, provider, registry, approver)

    outcome = await resume_conversation(persistence, CONV, loop=loop, limits=_limits())

    assert outcome.manual_intervention_required is False
    assert outcome.result is not None and outcome.result.text == "approved after resume"
    assert len(approver.requests) == 1  # 未决审批重新征求
    assert tool.calls == [{"path": "a"}]
    approvals = await persistence.list_approvals(RUN)
    assert len(approvals) == 1
    assert approvals[0].tool_call_id == "call_med"
    loaded = await persistence.load(CONV)
    assert loaded is not None
    assert loaded.status is RunStatus.COMPLETED
    assert loaded.pending_approval is None


async def test_recorded_approval_grant_is_loaded_and_not_reasked(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    args = {"path": "b"}
    state = _pending_state("call_med2", "medium_tool", args)
    await _capture(persistence, state)
    await persistence.record_approval(_approval("call_med2", args), holder=OLD)
    tool = _MediumTool()
    registry = _registry(tool)
    provider = FakeProvider([text_step("grant reused")])
    approver = ScriptedApprover([ApprovalDecision.DENIED])
    loop = _loop(tmp_path, persistence, provider, registry, approver)

    outcome = await resume_conversation(persistence, CONV, loop=loop, limits=_limits())

    assert outcome.result is not None and outcome.result.text == "grant reused"
    assert not approver.requests
    assert tool.calls == [{"path": "b"}]
    assert len(await persistence.list_approvals(RUN)) == 1


async def test_live_lease_blocks_resume(tmp_path: Path) -> None:
    persistence = await _open(tmp_path, pid_alive=lambda pid: True)
    state = _pending_state("call_1", "echo_tool", {"path": "a"})
    live_holder = "run_1:123:live"
    await persistence.acquire_lease(CONV, live_holder, ttl_seconds=300)
    state.version = await persistence.commit(state, 0, [], holder=live_holder)
    provider = FakeProvider([text_step("must not call")])
    loop = _loop(tmp_path, persistence, provider, _registry())

    with pytest.raises(ConversationBusyError) as excinfo:
        await resume_conversation(persistence, CONV, loop=loop, limits=_limits())

    assert excinfo.value.holder == live_holder
    assert not provider.requests
    assert await persistence.lease_holder(CONV) == live_holder


async def test_lookup_claim_states(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    state = _running_state([_user_message()])
    await _capture(persistence, state)
    assert await persistence.lookup_claim("missing") is None

    record = _record("call_l", "echo_tool", {"path": "l"})
    await persistence.claim_tool_call(record, holder=OLD)
    claimed = await persistence.lookup_claim("call_l")
    assert claimed is not None
    assert claimed.outcome is ClaimOutcome.ALREADY_CLAIMED
    assert claimed.result is None

    await persistence.complete_tool_call(
        "call_l", ToolResult.success("call_l", output="ok"), holder=OLD
    )
    done = await persistence.lookup_claim("call_l")
    assert done is not None
    assert done.outcome is ClaimOutcome.ALREADY_SUCCEEDED
    assert done.result is not None and done.result.output == "ok"


async def test_unknown_requires_manual_exception_directly(tmp_path: Path) -> None:
    """底层 loop.resume 抛出 ManualInterventionRequired（resume_conversation 转成结果）。"""
    persistence = await _open(tmp_path)
    state = _pending_state("call_w", "write_tool", {"path": "w"})
    await _capture(persistence, state)
    await persistence.claim_tool_call(_record("call_w", "write_tool", {"path": "w"}), holder=OLD)
    tool = _WriteTool()
    loop = _loop(tmp_path, persistence, FakeProvider([]), _registry(tool))

    with pytest.raises(ManualInterventionRequired) as excinfo:
        await loop.resume(state, _limits())

    assert excinfo.value.call_ids == ("call_w",)
    assert tool.calls == []
