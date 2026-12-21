"""M4-T4：SQLite tool claim/complete/reclaim 状态机与审批记录存取。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from reliable_agent.domain.approval import Approval
from reliable_agent.domain.context import ToolCallRecord
from reliable_agent.domain.errors import (
    DomainValidationError,
    ErrorCode,
    PersistenceError,
    PersistentStateError,
    ToolError,
)
from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.domain.persistence import ClaimOutcome, Persistence
from reliable_agent.domain.state import ConversationState, LeaseLostError, ToolCallState
from reliable_agent.domain.tools import ToolResult, ToolResultStatus
from reliable_agent.infrastructure.persistence import SqlitePersistence

CONV = "conv_1"
RUN = "run_1"
HOLDER = "run_1:123:nonce"


class _Clock:
    def __init__(self, value: float = 1000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


def _record(
    call_id: str = "call_1",
    *,
    state: ToolCallState = ToolCallState.CLAIMED,
    run_id: str = RUN,
    attempts: int = 0,
    args_digest: str = "a" * 64,
    tool_name: str = "read_file",
) -> ToolCallRecord:
    now = to_iso(utc_now())
    return ToolCallRecord(
        call_id=call_id,
        run_id=run_id,
        tool_name=tool_name,
        args_digest=args_digest,
        state=state,
        created_at=now,
        updated_at=now,
        attempts=attempts,
    )


def _state() -> ConversationState:
    state = ConversationState(conversation_id=CONV, run_id=RUN)
    state.start()
    return state


async def _setup(
    tmp_path: Path, *, clock: _Clock | None = None
) -> tuple[SqlitePersistence, _Clock]:
    clock = clock or _Clock()
    persistence = SqlitePersistence(tmp_path / "state.db", now=clock)
    await persistence.initialize()
    await persistence.acquire_lease(CONV, HOLDER)
    await persistence.commit(_state(), 0, [], holder=HOLDER)
    return persistence, clock


def _raw(tmp_path: Path, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
    connection = sqlite3.connect(tmp_path / "state.db")
    connection.row_factory = sqlite3.Row
    try:
        return list(connection.execute(sql, params).fetchall())
    finally:
        connection.close()


def test_sqlite_persistence_satisfies_protocol(tmp_path: Path) -> None:
    assert isinstance(SqlitePersistence(tmp_path / "state.db"), Persistence)


async def test_claim_new_call_returns_claimed_and_inserts_row(tmp_path: Path) -> None:
    persistence, _ = await _setup(tmp_path)
    record = _record()

    claim = await persistence.claim_tool_call(record, holder=HOLDER)

    assert claim.outcome is ClaimOutcome.CLAIMED
    assert claim.record == record
    assert claim.result is None
    rows = _raw(tmp_path, "SELECT * FROM tool_call WHERE call_id = 'call_1'")
    assert len(rows) == 1
    row = rows[0]
    assert row["state"] == "CLAIMED"
    assert row["attempts"] == 0
    assert row["result_json"] is None
    assert row["tool_name"] == "read_file"


async def test_second_claim_returns_already_claimed_without_new_row(tmp_path: Path) -> None:
    persistence, _ = await _setup(tmp_path)
    await persistence.claim_tool_call(_record(), holder=HOLDER)

    again = await persistence.claim_tool_call(_record(attempts=5), holder=HOLDER)

    assert again.outcome is ClaimOutcome.ALREADY_CLAIMED
    assert again.record.state is ToolCallState.CLAIMED
    assert again.result is None
    assert again.record.attempts == 0  # 使用库中既有记录，不被入参覆盖
    rows = _raw(tmp_path, "SELECT attempts FROM tool_call WHERE call_id = 'call_1'")
    assert len(rows) == 1 and rows[0]["attempts"] == 0


async def test_complete_success_then_claim_returns_stored_result(tmp_path: Path) -> None:
    persistence, _ = await _setup(tmp_path)
    await persistence.claim_tool_call(_record(), holder=HOLDER)
    result = ToolResult.success(
        "call_1",
        output={"content": "ok"},
        truncated=True,
        metadata={"attempts": 1},
    )

    await persistence.complete_tool_call("call_1", result, holder=HOLDER)
    claim = await persistence.claim_tool_call(_record(), holder=HOLDER)

    assert claim.outcome is ClaimOutcome.ALREADY_SUCCEEDED
    assert claim.record.state is ToolCallState.SUCCEEDED
    assert claim.result is not None
    assert claim.result.call_id == "call_1"
    assert claim.result.status is ToolResultStatus.SUCCESS
    assert claim.result.output == {"content": "ok"}
    assert claim.result.truncated is True
    assert claim.result.metadata == {"attempts": 1}
    row = _raw(tmp_path, "SELECT state, result_json FROM tool_call WHERE call_id = 'call_1'")[0]
    assert row["state"] == "SUCCEEDED"
    assert row["result_json"] is not None


@pytest.mark.parametrize(
    ("status", "expected_state", "expected_outcome"),
    [
        (ToolResultStatus.ERROR, ToolCallState.FAILED, ClaimOutcome.ALREADY_FAILED),
        (ToolResultStatus.DENIED, ToolCallState.FAILED, ClaimOutcome.ALREADY_FAILED),
        (ToolResultStatus.TIMEOUT, ToolCallState.FAILED, ClaimOutcome.ALREADY_FAILED),
        (ToolResultStatus.CANCELLED, ToolCallState.CANCELLED, ClaimOutcome.ALREADY_FAILED),
        (
            ToolResultStatus.UNKNOWN_OUTCOME,
            ToolCallState.UNKNOWN_OUTCOME,
            ClaimOutcome.UNKNOWN_OUTCOME,
        ),
    ],
)
async def test_complete_status_mapping(
    tmp_path: Path,
    status: ToolResultStatus,
    expected_state: ToolCallState,
    expected_outcome: ClaimOutcome,
) -> None:
    persistence, _ = await _setup(tmp_path)
    await persistence.claim_tool_call(_record(), holder=HOLDER)
    error = None
    if status in (
        ToolResultStatus.ERROR,
        ToolResultStatus.DENIED,
        ToolResultStatus.TIMEOUT,
        ToolResultStatus.CANCELLED,
    ):
        error = ToolError.of(ErrorCode.EXECUTION_FAILED, "failed")
    result = ToolResult(call_id="call_1", status=status, error=error)

    await persistence.complete_tool_call("call_1", result, holder=HOLDER)
    claim = await persistence.claim_tool_call(_record(), holder=HOLDER)

    assert claim.outcome is expected_outcome
    assert claim.record.state is expected_state
    assert claim.result is not None and claim.result.status is status


async def test_complete_idempotent_for_same_result_and_conflicts_for_different(
    tmp_path: Path,
) -> None:
    persistence, _ = await _setup(tmp_path)
    await persistence.claim_tool_call(_record(), holder=HOLDER)
    first = ToolResult.success("call_1", output="same")
    await persistence.complete_tool_call("call_1", first, holder=HOLDER)

    await persistence.complete_tool_call(
        "call_1", ToolResult.success("call_1", output="same"), holder=HOLDER
    )
    with pytest.raises(PersistentStateError, match="结果不同"):
        await persistence.complete_tool_call(
            "call_1", ToolResult.success("call_1", output="different"), holder=HOLDER
        )

    claim = await persistence.claim_tool_call(_record(), holder=HOLDER)
    assert claim.result is not None and claim.result.output == "same"


async def test_complete_validation_and_unknown_calls(tmp_path: Path) -> None:
    persistence, _ = await _setup(tmp_path)
    await persistence.claim_tool_call(_record(), holder=HOLDER)

    with pytest.raises(DomainValidationError, match="call_id"):
        await persistence.complete_tool_call(
            "call_1", ToolResult.success("other_call", output="x"), holder=HOLDER
        )
    with pytest.raises(PersistentStateError, match="未知 tool_call"):
        await persistence.complete_tool_call(
            "call_missing", ToolResult.success("call_missing", output="x"), holder=HOLDER
        )
    # 失败的 complete 不改变 claim 状态
    claim = await persistence.claim_tool_call(_record(), holder=HOLDER)
    assert claim.outcome is ClaimOutcome.ALREADY_CLAIMED


async def test_reclaim_resets_claim_and_increments_attempts(tmp_path: Path) -> None:
    persistence, _ = await _setup(tmp_path)
    await persistence.claim_tool_call(_record(), holder=HOLDER)

    reclaimed = await persistence.reclaim_tool_call("call_1", holder=HOLDER)
    assert reclaimed.state is ToolCallState.CLAIMED
    assert reclaimed.attempts == 1
    again = await persistence.reclaim_tool_call("call_1", holder=HOLDER)
    assert again.attempts == 2
    row = _raw(tmp_path, "SELECT attempts, state FROM tool_call WHERE call_id = 'call_1'")[0]
    assert row["attempts"] == 2 and row["state"] == "CLAIMED"

    await persistence.complete_tool_call(
        "call_1", ToolResult.success("call_1", output="ok"), holder=HOLDER
    )
    with pytest.raises(PersistentStateError, match="不能 reclaim"):
        await persistence.reclaim_tool_call("call_1", holder=HOLDER)


async def test_running_claim_returns_already_claimed_and_can_be_reclaimed(tmp_path: Path) -> None:
    persistence, _ = await _setup(tmp_path)
    await persistence.claim_tool_call(_record(), holder=HOLDER)
    connection = sqlite3.connect(tmp_path / "state.db")
    connection.execute("UPDATE tool_call SET state = 'RUNNING' WHERE call_id = 'call_1'")
    connection.commit()
    connection.close()

    claim = await persistence.claim_tool_call(_record(), holder=HOLDER)
    assert claim.outcome is ClaimOutcome.ALREADY_CLAIMED
    assert claim.record.state is ToolCallState.RUNNING

    reclaimed = await persistence.reclaim_tool_call("call_1", holder=HOLDER)
    assert reclaimed.state is ToolCallState.CLAIMED
    assert reclaimed.attempts == 1


async def test_claim_complete_reclaim_are_lease_fenced(tmp_path: Path) -> None:
    clock = _Clock()
    persistence, _ = await _setup(tmp_path, clock=clock)

    with pytest.raises(LeaseLostError):
        await persistence.claim_tool_call(_record(), holder="other_holder")
    assert _raw(tmp_path, "SELECT COUNT(*) AS n FROM tool_call")[0]["n"] == 0

    await persistence.claim_tool_call(_record(), holder=HOLDER)
    with pytest.raises(LeaseLostError):
        await persistence.complete_tool_call(
            "call_1", ToolResult.success("call_1", output="x"), holder="other_holder"
        )
    with pytest.raises(LeaseLostError):
        await persistence.reclaim_tool_call("call_1", holder="other_holder")
    row = _raw(tmp_path, "SELECT state, attempts FROM tool_call WHERE call_id = 'call_1'")[0]
    assert row["state"] == "CLAIMED" and row["attempts"] == 0

    clock.value = 2000.0  # 租约过期
    with pytest.raises(LeaseLostError):
        await persistence.complete_tool_call(
            "call_1", ToolResult.success("call_1", output="x"), holder=HOLDER
        )
    with pytest.raises(LeaseLostError):
        await persistence.reclaim_tool_call("call_1", holder=HOLDER)


async def test_claim_rejects_proposed_state_and_unknown_run(tmp_path: Path) -> None:
    persistence, _ = await _setup(tmp_path)

    with pytest.raises(DomainValidationError, match="CLAIMED"):
        await persistence.claim_tool_call(_record(state=ToolCallState.PROPOSED), holder=HOLDER)
    with pytest.raises(PersistenceError, match="run_state"):
        await persistence.claim_tool_call(_record("call_x", run_id="run_missing"), holder=HOLDER)


# ---- 审批记录 --------------------------------------------------------------


def _approval(
    approval_id: str = "appr_1",
    *,
    run_id: str = RUN,
    call_id: str = "call_1",
    scope: str = "once",
    granted_at: str = "2026-01-01T00:00:00Z",
) -> Approval:
    return Approval(
        approval_id=approval_id,
        run_id=run_id,
        tool_call_id=call_id,
        args_digest="a" * 64,
        scope=scope,
        granted_at=granted_at,
    )


async def test_record_and_list_approvals_roundtrip(tmp_path: Path) -> None:
    persistence, _ = await _setup(tmp_path)
    first = _approval("appr_1", call_id="call_1")
    second = _approval("appr_2", call_id="call_2", granted_at="2026-01-02T00:00:00Z")

    await persistence.record_approval(first, holder=HOLDER)
    await persistence.record_approval(second, holder=HOLDER)

    assert await persistence.list_approvals(RUN) == (first, second)
    assert await persistence.list_approvals("run_other") == ()


async def test_record_approval_is_idempotent_and_conflicts_on_changed_content(
    tmp_path: Path,
) -> None:
    persistence, _ = await _setup(tmp_path)
    approval = _approval()
    await persistence.record_approval(approval, holder=HOLDER)
    await persistence.record_approval(approval, holder=HOLDER)

    with pytest.raises(PersistentStateError, match="内容不同"):
        await persistence.record_approval(_approval(scope="always"), holder=HOLDER)
    assert await persistence.list_approvals(RUN) == (approval,)


async def test_record_approval_is_lease_fenced(tmp_path: Path) -> None:
    clock = _Clock()
    persistence, _ = await _setup(tmp_path, clock=clock)

    with pytest.raises(LeaseLostError):
        await persistence.record_approval(_approval(), holder="other_holder")
    assert await persistence.list_approvals(RUN) == ()

    clock.value = 2000.0
    with pytest.raises(LeaseLostError):
        await persistence.record_approval(_approval(), holder=HOLDER)
    assert await persistence.list_approvals(RUN) == ()


async def test_list_approvals_isolated_per_run(tmp_path: Path) -> None:
    persistence, _ = await _setup(tmp_path)
    first = _approval("appr_1")
    await persistence.record_approval(first, holder=HOLDER)

    state2 = ConversationState(conversation_id="conv_2", run_id="run_2")
    state2.start()
    holder2 = "run_2:456:nonce_b"
    await persistence.acquire_lease("conv_2", holder2)
    await persistence.commit(state2, 0, [], holder=holder2)
    second = _approval("appr_2", run_id="run_2", call_id="call_2")
    await persistence.record_approval(second, holder=holder2)

    assert await persistence.list_approvals(RUN) == (first,)
    assert await persistence.list_approvals("run_2") == (second,)


async def test_claim_same_call_id_with_different_args_is_rejected(tmp_path: Path) -> None:
    persistence, _ = await _setup(tmp_path)
    await persistence.claim_tool_call(_record(), holder=HOLDER)

    with pytest.raises(PersistentStateError, match="不一致"):
        await persistence.claim_tool_call(_record(args_digest="b" * 64), holder=HOLDER)
    with pytest.raises(PersistentStateError, match="不一致"):
        await persistence.claim_tool_call(_record(tool_name="search_text"), holder=HOLDER)
    row = _raw(tmp_path, "SELECT args_digest, state FROM tool_call WHERE call_id = 'call_1'")[0]
    assert row["args_digest"] == "a" * 64 and row["state"] == "CLAIMED"
