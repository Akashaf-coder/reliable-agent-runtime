"""M4-T5：AgentLoop 的 persistence checkpoint、claim/complete 与审批记录。"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from reliable_agent.application.agent_loop import DefaultAgentLoop
from reliable_agent.application.approvers import ScriptedApprover
from reliable_agent.application.event_sinks import InMemoryEventSink
from reliable_agent.application.policy import StaticRiskPolicy
from reliable_agent.application.tool_registry import InMemoryToolRegistry
from reliable_agent.domain.approval import ApprovalDecision, ApprovalRequest
from reliable_agent.domain.context import ToolCallRecord, ToolContext
from reliable_agent.domain.digest import stable_digest
from reliable_agent.domain.events import EventType
from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.domain.messages import ModelRequest, ModelResponse, ToolCall
from reliable_agent.domain.persistence import ClaimOutcome
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.state import (
    ConversationState,
    LeaseLostError,
    RunLimits,
    RunStatus,
    RunTermination,
    ToolCallState,
)
from reliable_agent.domain.tools import ToolResult
from reliable_agent.infrastructure.persistence import (
    SqliteConversationGuard,
    SqlitePersistence,
)
from reliable_agent.infrastructure.providers.fake import (
    FakeProvider,
    FaultKind,
    fault_step,
    text_step,
    tool_step,
)
from tests.factories import make_message

CONV = "conv_1"
RUN = "run_1"


class _EchoTool:
    name = "echo_tool"
    description = "回显参数内容"
    input_schema: Mapping[str, Any] = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "additionalProperties": False,
    }
    risk = Risk.LOW
    side_effect = SideEffect.NONE

    def __init__(self, on_execute: Callable[[ToolContext], None] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._on_execute = on_execute

    async def execute(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls.append(dict(arguments))
        if self._on_execute is not None:
            self._on_execute(ctx)
        return ToolResult.success(
            ctx.tool_call_id,
            output={"echo": arguments.get("path", ""), "call": ctx.tool_call_id},
        )


class _MediumTool(_EchoTool):
    name = "medium_tool"
    risk = Risk.MEDIUM


class _LeaseOnlyGuard:
    """没有心跳的 guard：用于测试租约中途过期（真实 guard 有心跳）。"""

    def __init__(self, persistence: SqlitePersistence) -> None:
        self._persistence = persistence

    async def acquire(self, conversation_id: str, holder: str) -> None:
        await self._persistence.acquire_lease(conversation_id, holder, ttl_seconds=10)

    def assert_held(self, conversation_id: str, holder: str) -> None:
        self._persistence.assert_lease_held(conversation_id, holder)

    async def release(self, conversation_id: str, holder: str) -> None:
        await self._persistence.release_lease(conversation_id, holder)


class _ObservingProvider:
    """包装 FakeProvider，在每次真正调用前查询数据库（验证 intent 已提交）。"""

    name = "observing"

    def __init__(
        self,
        inner: FakeProvider,
        on_complete: Callable[[int], None],
    ) -> None:
        self._inner = inner
        self._on_complete = on_complete
        self.call_count = 0

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.call_count += 1
        self._on_complete(self.call_count)
        return await self._inner.complete(request)


def _new_state() -> ConversationState:
    state = ConversationState(conversation_id=CONV, run_id=RUN)
    state.append_message(make_message(content="问题", role="user"))
    return state


def _registry(
    tool: _EchoTool | None = None, *, policy: StaticRiskPolicy | None = None
) -> InMemoryToolRegistry:
    registry = InMemoryToolRegistry(policy or StaticRiskPolicy())
    registry.register(tool or _EchoTool())
    return registry


def _loop(
    tmp_path: Path,
    *,
    persistence: SqlitePersistence,
    provider: Any,
    registry: InMemoryToolRegistry,
    guard: Any = None,
    events: InMemoryEventSink | None = None,
    approver: Any = None,
) -> DefaultAgentLoop:
    return DefaultAgentLoop(
        provider=provider,
        tools=registry,
        guard=guard or SqliteConversationGuard(persistence),
        workspace_root=tmp_path,
        model="test-model",
        events=events,
        approver=approver,
        persistence=persistence,
    )


async def _open(tmp_path: Path, **kwargs: Any) -> SqlitePersistence:
    persistence = SqlitePersistence(tmp_path / "state.db", **kwargs)
    await persistence.initialize()
    return persistence


def _fetch_events(path: Path) -> list[sqlite3.Row]:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        return list(connection.execute("SELECT * FROM event ORDER BY seq").fetchall())
    finally:
        connection.close()


def _event_types(path: Path) -> list[str]:
    return [str(row["event_type"]) for row in _fetch_events(path)]


async def test_loop_commits_state_messages_events_and_tool_claim(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    tool = _EchoTool()
    registry = _registry(tool)
    provider = FakeProvider(
        [
            tool_step(ToolCall(id="call_1", name="echo_tool", arguments={"path": "a.py"})),
            text_step("完成了"),
        ]
    )
    sink = InMemoryEventSink()
    loop = _loop(
        tmp_path, persistence=persistence, provider=provider, registry=registry, events=sink
    )
    state = _new_state()

    result = await loop.run(state, RunLimits(max_steps=5, deadline_seconds=30))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert result.text == "完成了"
    assert state.status is RunStatus.COMPLETED
    loaded = await persistence.load(CONV)
    assert loaded is not None
    assert loaded.status is RunStatus.COMPLETED
    assert loaded.step == state.step
    assert loaded.version == state.version > 0
    assert loaded.messages == state.messages
    assert await persistence.lease_holder(CONV) is None

    connection = sqlite3.connect(tmp_path / "state.db")
    try:
        row = connection.execute(
            "SELECT state, result_json FROM tool_call WHERE call_id = 'call_1'"
        ).fetchone()
    finally:
        connection.close()
    assert row is not None and row[0] == "SUCCEEDED" and row[1] is not None
    assert tool.calls == [{"path": "a.py"}]

    types = _event_types(tmp_path / "state.db")
    assert types[0] == "run.started"
    assert types[-1] == "run.completed"
    assert types.count("model.requested") == 2
    assert types.count("model.responded") == 2
    assert types.count("tool.proposed") == 1
    assert types.count("tool.claimed") == 1
    assert types.count("tool.completed") == 1
    assert (
        types.index("tool.proposed") < types.index("tool.claimed") < types.index("tool.completed")
    )
    assert types.index("tool.completed") < len(types) - 1
    # 实时 sink 仍收到事件；数据库是权威副本
    assert len(sink.of_type(EventType.RUN_COMPLETED)) == 1
    assert len(_fetch_events(tmp_path / "state.db")) == len(
        set(r["event_id"] for r in _fetch_events(tmp_path / "state.db"))
    )


async def test_checkpoints_commit_intent_and_claim_before_external_calls(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    path = tmp_path / "state.db"
    observed: dict[str, object] = {}

    def on_tool_execute(ctx: ToolContext) -> None:
        connection = sqlite3.connect(path)
        try:
            row = connection.execute(
                "SELECT state FROM tool_call WHERE call_id = ?", (ctx.tool_call_id,)
            ).fetchone()
            proposed = connection.execute(
                "SELECT COUNT(*) FROM event WHERE event_type = 'tool.proposed'"
            ).fetchone()[0]
            observed["claim_state"] = row[0] if row is not None else None
            observed["proposed_count"] = proposed
        finally:
            connection.close()

    tool = _EchoTool(on_tool_execute)
    registry = _registry(tool)
    provider_checks: list[tuple[str, int, int]] = []

    def on_model_complete(_: int) -> None:
        connection = sqlite3.connect(path)
        try:
            row = connection.execute("SELECT status, step FROM run_state").fetchone()
            count = connection.execute(
                "SELECT COUNT(*) FROM event WHERE event_type = 'model.requested'"
            ).fetchone()[0]
            provider_checks.append((str(row[0]), int(row[1]), int(count)))
        finally:
            connection.close()

    inner = FakeProvider(
        [
            tool_step(ToolCall(id="call_1", name="echo_tool", arguments={"path": "a"})),
            text_step("ok"),
        ]
    )
    provider = _ObservingProvider(inner, on_model_complete)
    loop = _loop(tmp_path, persistence=persistence, provider=provider, registry=registry)

    result = await loop.run(_new_state(), RunLimits(max_steps=5, deadline_seconds=30))

    assert result.termination is RunTermination.FINAL_ANSWER
    # 每次 provider.complete 被调用时，本次 model.requested 已经提交且状态是 RUNNING
    assert provider_checks == [("RUNNING", 1, 1), ("RUNNING", 2, 2)]
    # tool.execute 执行时，claim 已提交且意图事件已落库
    assert observed["claim_state"] == "CLAIMED"
    assert observed["proposed_count"] == 1


async def test_approval_flow_persists_approval_and_waiting_checkpoint(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    tool = _MediumTool()
    registry = _registry(tool)
    observed: dict[str, object] = {}

    class _ObservingApprover:
        async def request(self, request: ApprovalRequest) -> ApprovalDecision:
            connection = sqlite3.connect(tmp_path / "state.db")
            try:
                row = connection.execute(
                    "SELECT status, pending_approval FROM run_state"
                ).fetchone()
                requested = connection.execute(
                    "SELECT COUNT(*) FROM event WHERE event_type = 'tool.approval_requested'"
                ).fetchone()[0]
                claims = connection.execute("SELECT COUNT(*) FROM tool_call").fetchone()[0]
                observed["status"] = row[0]
                observed["pending_approval"] = row[1]
                observed["requested"] = requested
                observed["claims"] = claims
                observed["approval_id"] = request.approval_id
            finally:
                connection.close()
            return ApprovalDecision.APPROVED

    provider = FakeProvider(
        [
            tool_step(ToolCall(id="call_med", name="medium_tool", arguments={"path": "a"})),
            text_step("approved done"),
        ]
    )
    loop = _loop(
        tmp_path,
        persistence=persistence,
        provider=provider,
        registry=registry,
        approver=_ObservingApprover(),
    )
    state = _new_state()

    result = await loop.run(state, RunLimits(max_steps=5, deadline_seconds=30))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert observed["status"] == "WAITING_APPROVAL"
    assert observed["pending_approval"] == observed["approval_id"]
    assert observed["requested"] == 1
    assert observed["claims"] == 0  # 审批通过前没有 claim
    assert len(tool.calls) == 1

    approvals = await persistence.list_approvals(RUN)
    assert len(approvals) == 1
    assert approvals[0].approval_id == observed["approval_id"]
    assert approvals[0].tool_call_id == "call_med"
    assert approvals[0].args_digest == stable_digest({"path": "a"})

    types = _event_types(tmp_path / "state.db")
    for event_type in (
        "tool.approval_requested",
        "tool.approved",
        "tool.claimed",
        "tool.completed",
    ):
        assert event_type in types
    assert (
        types.index("tool.approval_requested")
        < types.index("tool.approved")
        < types.index("tool.claimed")
        < types.index("tool.completed")
    )
    loaded = await persistence.load(CONV)
    assert loaded is not None
    assert loaded.status is RunStatus.COMPLETED
    assert loaded.pending_approval is None


async def test_denied_approval_never_claims_or_executes(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    tool = _MediumTool()
    registry = _registry(tool)
    provider = FakeProvider(
        [
            tool_step(ToolCall(id="call_med", name="medium_tool", arguments={"path": "a"})),
            text_step("denied done"),
        ]
    )
    loop = _loop(
        tmp_path,
        persistence=persistence,
        provider=provider,
        registry=registry,
        approver=ScriptedApprover([ApprovalDecision.DENIED]),
    )

    result = await loop.run(_new_state(), RunLimits(max_steps=5, deadline_seconds=30))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert tool.calls == []
    assert await persistence.list_approvals(RUN) == ()
    connection = sqlite3.connect(tmp_path / "state.db")
    try:
        assert connection.execute("SELECT COUNT(*) FROM tool_call").fetchone()[0] == 0
    finally:
        connection.close()
    types = _event_types(tmp_path / "state.db")
    assert "tool.denied" in types
    assert "tool.claimed" not in types
    loaded = await persistence.load(CONV)
    assert loaded is not None
    tool_messages = [m for m in loaded.messages if m.role == "tool"]
    assert len(tool_messages) == 1
    assert tool_messages[0].metadata["status"] == "denied"


async def test_existing_terminal_claim_result_is_reused_without_execution(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    pre_holder = "pre:123:nonce"
    await persistence.acquire_lease(CONV, pre_holder, ttl_seconds=30)
    state = _new_state()
    state.start()
    state.begin_step()
    state.version = await persistence.commit(state, 0, [], holder=pre_holder)

    call = ToolCall(id="call_cached", name="echo_tool", arguments={"path": "cached"})
    record = ToolCallRecord(
        call_id=call.id,
        run_id=RUN,
        tool_name=call.name,
        args_digest=stable_digest({"path": "cached"}),
        state=ToolCallState.CLAIMED,
        created_at=to_iso(utc_now()),
        updated_at=to_iso(utc_now()),
    )
    claim = await persistence.claim_tool_call(record, holder=pre_holder)
    assert claim.outcome is ClaimOutcome.CLAIMED
    await persistence.complete_tool_call(
        call.id,
        ToolResult.success(call.id, output={"cached": "yes"}),
        holder=pre_holder,
    )
    await persistence.release_lease(CONV, pre_holder)

    tool = _EchoTool()
    registry = _registry(tool)
    provider = FakeProvider([tool_step(call), text_step("cached done")])
    loop = _loop(tmp_path, persistence=persistence, provider=provider, registry=registry)

    result = await loop.run(state, RunLimits(max_steps=5, deadline_seconds=30))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert tool.calls == []  # 不重复执行
    loaded = await persistence.load(CONV)
    assert loaded is not None
    tool_messages = [m for m in loaded.messages if m.role == "tool"]
    assert len(tool_messages) == 1
    assert "cached" in tool_messages[0].content
    row = sqlite3.connect(tmp_path / "state.db")
    try:
        assert (
            row.execute("SELECT state FROM tool_call WHERE call_id = ?", (call.id,)).fetchone()[0]
            == "SUCCEEDED"
        )
    finally:
        row.close()


async def test_lease_lost_mid_run_raises_and_keeps_last_checkpoint(tmp_path: Path) -> None:
    clock_value = [1000.0]
    persistence = await _open(tmp_path, now=lambda: clock_value[0], pid_alive=lambda pid: True)
    inner = FakeProvider([text_step("done")])

    class _AdvancingProvider:
        name = "advancing"

        async def complete(self, request: ModelRequest) -> ModelResponse:
            clock_value[0] += 1000.0  # 让没有心跳的租约在响应返回前过期
            return await inner.complete(request)

    loop = _loop(
        tmp_path,
        persistence=persistence,
        provider=_AdvancingProvider(),
        registry=_registry(),
        guard=_LeaseOnlyGuard(persistence),
    )
    state = _new_state()

    with pytest.raises(LeaseLostError):
        await loop.run(state, RunLimits(max_steps=3, deadline_seconds=30))

    loaded = await persistence.load(CONV)
    assert loaded is not None
    assert loaded.status is RunStatus.RUNNING  # 最后一次 checkpoint 的状态，不能伪装成 FAILED
    assert loaded.step == 1
    assert [m.role for m in loaded.messages] == ["user"]  # 未提交的 assistant 消息不在库里
    assert len(state.messages) == 2  # 内存里已追加，但权威状态仍是最后一次 commit
    types = _event_types(tmp_path / "state.db")
    assert types[-1] == "model.requested"
    assert "run.failed" not in types
    assert "model.responded" not in types


async def test_provider_error_terminal_state_is_committed(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    provider = FakeProvider([fault_step(FaultKind.FATAL, message="provider down")])
    loop = _loop(
        tmp_path,
        persistence=persistence,
        provider=provider,
        registry=_registry(),
    )

    result = await loop.run(_new_state(), RunLimits(max_steps=3, deadline_seconds=30))

    assert result.termination is RunTermination.FAILED
    loaded = await persistence.load(CONV)
    assert loaded is not None
    assert loaded.status is RunStatus.FAILED
    types = _event_types(tmp_path / "state.db")
    assert types[-1] == "run.failed"
    assert "model.responded" in types


async def test_no_persistence_behavior_unchanged(tmp_path: Path) -> None:
    tool = _EchoTool()
    provider = FakeProvider([text_step("hello")])
    loop = DefaultAgentLoop(
        provider=provider,
        tools=_registry(tool),
        guard=SqliteConversationGuard(await _open(tmp_path)),
        workspace_root=tmp_path,
        model="test-model",
    )
    state = _new_state()

    result = await loop.run(state, RunLimits(max_steps=2, deadline_seconds=30))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert state.status is RunStatus.COMPLETED
    assert state.version == 0  # persistence=None 时没有版本推进
