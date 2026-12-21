"""M4-T1：持久化协议与 claim 结果类型（ADR-0008 §3）。"""

from __future__ import annotations

import inspect
from collections.abc import Sequence

import pytest

from reliable_agent.domain import (
    Approval,
    ClaimOutcome,
    ClaimResult,
    Persistence,
    PersistenceError,
    PersistentStateError,
    SchemaVersionError,
    ToolCallRecord,
    ToolCallState,
    ToolResult,
    ToolResultStatus,
    VersionConflict,
)
from reliable_agent.domain.errors import DomainError, DomainValidationError, ErrorCode, ToolError
from reliable_agent.domain.events import RuntimeEvent
from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.domain.state import ConversationState

_DIGEST = "a" * 64
_NOW = to_iso(utc_now())


def _record(state: ToolCallState, call_id: str = "call_1") -> ToolCallRecord:
    return ToolCallRecord(
        call_id=call_id,
        run_id="run_1",
        tool_name="read_file",
        args_digest=_DIGEST,
        state=state,
        created_at=_NOW,
        updated_at=_NOW,
    )


def _success(call_id: str = "call_1") -> ToolResult:
    return ToolResult.success(call_id, output="ok")


def _failed(call_id: str = "call_1") -> ToolResult:
    return ToolResult.failure(call_id, ToolError.of(ErrorCode.EXECUTION_FAILED, "工具失败"))


def _unknown(call_id: str = "call_1") -> ToolResult:
    return ToolResult(call_id=call_id, status=ToolResultStatus.UNKNOWN_OUTCOME)


# ---- ClaimOutcome / ClaimResult -------------------------------------------


def test_claim_outcomes_are_stable_strings() -> None:
    assert [outcome.value for outcome in ClaimOutcome] == [
        "claimed",
        "already_claimed",
        "already_succeeded",
        "already_failed",
        "unknown_outcome",
    ]


@pytest.mark.parametrize(
    ("state", "result_factory"),
    [
        (ToolCallState.CLAIMED, None),
        (ToolCallState.RUNNING, None),
        (ToolCallState.SUCCEEDED, _success),
        (ToolCallState.FAILED, _failed),
        (ToolCallState.CANCELLED, _failed),
        (ToolCallState.UNKNOWN_OUTCOME, _unknown),
    ],
)
def test_claim_outcome_matches_record_state(state: ToolCallState, result_factory: object) -> None:
    outcome = {
        ToolCallState.CLAIMED: ClaimOutcome.CLAIMED,
        ToolCallState.RUNNING: ClaimOutcome.ALREADY_CLAIMED,
        ToolCallState.SUCCEEDED: ClaimOutcome.ALREADY_SUCCEEDED,
        ToolCallState.FAILED: ClaimOutcome.ALREADY_FAILED,
        ToolCallState.CANCELLED: ClaimOutcome.ALREADY_FAILED,
        ToolCallState.UNKNOWN_OUTCOME: ClaimOutcome.UNKNOWN_OUTCOME,
    }[state]
    result = result_factory() if callable(result_factory) else None

    claim = ClaimResult(outcome=outcome, record=_record(state), result=result)

    assert claim.outcome is outcome
    assert claim.record.state is state


def test_claim_result_rejects_state_outcome_mismatch() -> None:
    with pytest.raises(DomainValidationError, match="不一致"):
        ClaimResult(outcome=ClaimOutcome.CLAIMED, record=_record(ToolCallState.RUNNING))


def test_claim_result_requires_result_for_terminal_outcomes() -> None:
    with pytest.raises(DomainValidationError, match="必须携带既有结果"):
        ClaimResult(
            outcome=ClaimOutcome.ALREADY_SUCCEEDED,
            record=_record(ToolCallState.SUCCEEDED),
        )


def test_claim_result_rejects_result_for_claimed_outcome() -> None:
    with pytest.raises(DomainValidationError, match="不应携带工具结果"):
        ClaimResult(
            outcome=ClaimOutcome.CLAIMED,
            record=_record(ToolCallState.CLAIMED),
            result=_success(),
        )


def test_claim_result_checks_result_call_id() -> None:
    with pytest.raises(DomainValidationError, match="call_id"):
        ClaimResult(
            outcome=ClaimOutcome.ALREADY_SUCCEEDED,
            record=_record(ToolCallState.SUCCEEDED, call_id="call_1"),
            result=_success("call_other"),
        )


def test_claim_result_rejects_wrong_types() -> None:
    with pytest.raises(DomainValidationError):
        ClaimResult(outcome="claimed", record=_record(ToolCallState.CLAIMED))  # type: ignore[arg-type]
    with pytest.raises(DomainValidationError):
        ClaimResult(outcome=ClaimOutcome.CLAIMED, record="not-a-record")  # type: ignore[arg-type]


# ---- 错误类型 --------------------------------------------------------------


def test_persistence_error_hierarchy() -> None:
    assert issubclass(PersistenceError, DomainError)
    assert issubclass(VersionConflict, PersistenceError)
    assert issubclass(SchemaVersionError, PersistenceError)
    assert issubclass(PersistentStateError, PersistenceError)


def test_version_conflict_details() -> None:
    error = VersionConflict("conv_1", expected_version=2, actual_version=5)

    assert error.conversation_id == "conv_1"
    assert error.expected_version == 2
    assert error.actual_version == 5
    assert "conv_1" in str(error)


def test_schema_version_error_details() -> None:
    error = SchemaVersionError(found=9, supported=1)

    assert error.found == 9
    assert error.supported == 1
    assert "9" in str(error) and "1" in str(error)


# ---- Persistence Protocol --------------------------------------------------


class _StubPersistence:
    """只为 runtime_checkable 结构检查用的空实现。"""

    async def load(self, conversation_id: str) -> ConversationState | None:
        return None

    async def commit(
        self,
        state: ConversationState,
        expected_version: int,
        events: Sequence[RuntimeEvent],
        *,
        holder: str,
    ) -> int:
        return expected_version + 1

    async def append_events(self, events: Sequence[RuntimeEvent]) -> None:
        return None

    async def lookup_claim(self, call_id: str) -> ClaimResult | None:
        return None

    async def claim_tool_call(self, record: ToolCallRecord, *, holder: str) -> ClaimResult:
        return ClaimResult(outcome=ClaimOutcome.CLAIMED, record=record)

    async def complete_tool_call(self, call_id: str, result: ToolResult, *, holder: str) -> None:
        return None

    async def reclaim_tool_call(self, call_id: str, *, holder: str) -> ToolCallRecord:
        return _record(ToolCallState.CLAIMED, call_id)

    async def record_approval(self, approval: Approval, *, holder: str) -> None:
        return None

    async def list_approvals(self, run_id: str) -> Sequence[Approval]:
        return ()

    async def acquire_lease(
        self, conversation_id: str, holder: str, *, ttl_seconds: float = 300.0
    ) -> None:
        return None

    async def renew_lease(
        self, conversation_id: str, holder: str, *, ttl_seconds: float = 300.0
    ) -> None:
        return None

    async def release_lease(self, conversation_id: str, holder: str) -> None:
        return None

    async def lease_holder(self, conversation_id: str) -> str | None:
        return None


def test_stub_satisfies_persistence_protocol() -> None:
    assert isinstance(_StubPersistence(), Persistence)


def test_protocol_requires_all_v05_methods() -> None:
    for name in (
        "load",
        "commit",
        "append_events",
        "lookup_claim",
        "claim_tool_call",
        "complete_tool_call",
        "reclaim_tool_call",
        "record_approval",
        "list_approvals",
        "acquire_lease",
        "renew_lease",
        "release_lease",
        "lease_holder",
    ):
        assert name in Persistence.__dict__ or hasattr(Persistence, name)


def test_holder_is_keyword_only_on_state_changing_methods() -> None:
    for name in (
        "commit",
        "claim_tool_call",
        "complete_tool_call",
        "reclaim_tool_call",
        "record_approval",
    ):
        parameter = inspect.signature(getattr(Persistence, name)).parameters["holder"]
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, name


def test_lease_ttl_defaults_to_300_seconds() -> None:
    for name in ("acquire_lease", "renew_lease"):
        parameter = inspect.signature(getattr(Persistence, name)).parameters["ttl_seconds"]
        assert parameter.default == 300.0
