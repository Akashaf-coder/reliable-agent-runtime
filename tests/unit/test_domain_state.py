"""运行状态机（规范 §6.2 + ADR-0002）。

转换表在本文件中以独立 oracle 形式重写一遍：如果实现与规范/ADR 不一致，
这个测试必须失败，而不是跟着实现一起改。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.domain.state import (
    TERMINAL_STATUSES,
    ConversationState,
    InvalidStateTransition,
    RunLimits,
    RunNotActiveError,
    RunStatus,
    is_transition_allowed,
)
from tests.factories import make_message, make_state

ALL_STATUSES = tuple(RunStatus)


def status_of(state: ConversationState) -> RunStatus:
    """通过函数读取状态，避免 mypy 把原地状态变更误判为"不可能的分支"。"""
    return state.status


EXPECTED_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.CREATED: frozenset({RunStatus.RUNNING, RunStatus.CANCELLED}),
    RunStatus.RUNNING: frozenset(
        {
            RunStatus.RUNNING,
            RunStatus.WAITING_APPROVAL,
            RunStatus.COMPLETED,
            RunStatus.LIMIT_REACHED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }
    ),
    RunStatus.WAITING_APPROVAL: frozenset(
        {
            RunStatus.WAITING_APPROVAL,
            RunStatus.RUNNING,
            RunStatus.LIMIT_REACHED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }
    ),
    RunStatus.COMPLETED: frozenset(),
    RunStatus.LIMIT_REACHED: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.CANCELLED: frozenset(),
}


@pytest.mark.parametrize("current", ALL_STATUSES)
@pytest.mark.parametrize("target", ALL_STATUSES)
def test_transition_table_matches_adr(current: RunStatus, target: RunStatus) -> None:
    expected = target in EXPECTED_TRANSITIONS[current]
    assert is_transition_allowed(current, target) is expected


def test_terminal_statuses_are_exactly_four() -> None:
    """ADR-0005：LIMIT_REACHED 也是终态。"""
    assert {
        RunStatus.COMPLETED,
        RunStatus.LIMIT_REACHED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    } == TERMINAL_STATUSES


@pytest.mark.parametrize("status", sorted(TERMINAL_STATUSES, key=str))
def test_terminal_states_are_sticky(status: RunStatus) -> None:
    state = make_state(status)
    assert state.is_terminal is True
    with pytest.raises(InvalidStateTransition):
        state.start()
    with pytest.raises(RunNotActiveError):
        state.begin_step()
    with pytest.raises(RunNotActiveError):
        state.append_message(make_message())


def test_created_run_cannot_begin_step() -> None:
    state = make_state(RunStatus.CREATED)
    with pytest.raises(RunNotActiveError):
        state.begin_step()


def test_begin_step_increments_from_one() -> None:
    state = make_state()
    state.start()
    assert state.begin_step() == 1
    assert state.begin_step() == 2
    assert state.step == 2


def test_resume_only_from_running() -> None:
    running = make_state(RunStatus.RUNNING)
    running.resume()  # RUNNING -> RUNNING 合法
    assert running.status is RunStatus.RUNNING

    waiting = make_state(RunStatus.WAITING_APPROVAL)
    with pytest.raises(InvalidStateTransition):
        waiting.resume()


def test_waiting_for_approval_records_pending_id() -> None:
    state = make_state(RunStatus.RUNNING)
    state.wait_for_approval("approval_1")
    assert status_of(state) is RunStatus.WAITING_APPROVAL
    assert state.pending_approval == "approval_1"

    state.resolve_approval()
    assert status_of(state) is RunStatus.RUNNING
    assert state.pending_approval is None


def test_waiting_twice_queues_next_approval() -> None:
    state = make_state(RunStatus.RUNNING)
    state.wait_for_approval("approval_1")
    state.wait_for_approval("approval_2")
    assert state.pending_approval == "approval_2"


@pytest.mark.parametrize("status", sorted(TERMINAL_STATUSES - {RunStatus.COMPLETED}, key=str))
def test_waiting_approval_can_terminate_without_resuming(status: RunStatus) -> None:
    """等待审批可以被失败或取消终止，且不会留下悬挂的 pending_approval。"""
    state = make_state(RunStatus.WAITING_APPROVAL)
    if status is RunStatus.FAILED:
        state.fail()
    else:
        state.cancel()
    assert state.pending_approval is None
    assert state.is_terminal is True


def test_waiting_approval_cannot_complete_directly() -> None:
    """必须先把审批状态解决掉（回到 RUNNING），才允许完成运行。"""
    state = make_state(RunStatus.WAITING_APPROVAL)
    with pytest.raises(InvalidStateTransition):
        state.complete("done")
    assert status_of(state) is RunStatus.WAITING_APPROVAL

    state.resolve_approval()
    state.complete("done")
    assert state.is_terminal is True
    assert state.summary == "done"


def test_complete_records_summary() -> None:
    state = make_state(RunStatus.RUNNING)
    state.complete("完成：读取了 3 个文件")
    assert state.summary == "完成：读取了 3 个文件"


def test_append_message_keeps_order() -> None:
    state = make_state(RunStatus.RUNNING)
    first, second = make_message(), make_message()
    state.append_message(first)
    state.append_message(second)
    assert state.messages == [first, second]


def test_append_message_rejects_non_message() -> None:
    state = make_state(RunStatus.RUNNING)
    with pytest.raises(DomainValidationError):
        state.append_message({"role": "user"})  # type: ignore[arg-type]


def test_record_fact_requires_json_serializable() -> None:
    state = make_state(RunStatus.RUNNING)
    state.record_fact("files_read", ["a.py", "b.py"])
    assert state.facts["files_read"] == ["a.py", "b.py"]

    with pytest.raises(DomainValidationError):
        state.record_fact("bad", datetime(2026, 11, 11, tzinfo=UTC))


def test_record_fact_rejects_nan() -> None:
    state = make_state(RunStatus.RUNNING)
    with pytest.raises(DomainValidationError):
        state.record_fact("bad", float("nan"))


def test_snapshot_is_independent_for_mutable_containers() -> None:
    state = make_state(RunStatus.RUNNING)
    state.append_message(make_message())
    snapshot = state.to_snapshot()

    state.append_message(make_message())
    state.record_fact("k", 1)

    assert len(snapshot.messages) == 1
    assert snapshot.facts == {}
    assert snapshot.status is RunStatus.RUNNING


def test_state_rejects_invalid_construction() -> None:
    with pytest.raises(DomainValidationError):
        ConversationState(conversation_id="", run_id="run_1")
    with pytest.raises(DomainValidationError):
        ConversationState(conversation_id="conv_1", run_id="")
    with pytest.raises(DomainValidationError):
        ConversationState(conversation_id="conv_1", run_id="run_1", status="RUNNING")  # type: ignore[arg-type]
    with pytest.raises(DomainValidationError):
        ConversationState(conversation_id="conv_1", run_id="run_1", step=-1)


def test_replace_does_not_bypass_validation() -> None:
    state = make_state()
    with pytest.raises(DomainValidationError):
        replace(state, status="BOGUS")  # type: ignore[arg-type]


# ---- RunLimits ------------------------------------------------------------


def test_run_limits_accepts_optional_fields() -> None:
    limits = RunLimits(max_steps=3)
    assert limits.deadline_seconds is None
    assert limits.max_tool_calls is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_steps": 0},
        {"max_steps": -1},
        {"max_steps": True},
        {"max_steps": 1, "deadline_seconds": 0},
        {"max_steps": 1, "max_tool_calls": 0},
    ],
)
def test_run_limits_rejects_invalid(kwargs: dict[str, object]) -> None:
    with pytest.raises(DomainValidationError):
        RunLimits(**kwargs)  # type: ignore[arg-type]
