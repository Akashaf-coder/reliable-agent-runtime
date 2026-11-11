"""上下文对象与取消信号（ADR-0001）。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from reliable_agent.domain.context import (
    Approval,
    CancelToken,
    PolicyContext,
    ToolContext,
    ToolRuntimeConfig,
)
from reliable_agent.domain.digest import stable_digest
from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.domain.events import RuntimeEvent
from reliable_agent.domain.protocols import EventSink
from reliable_agent.domain.risk import Risk, SideEffect
from tests.factories import make_approval, make_event, make_tool_context

# ---- CancelToken ----------------------------------------------------------


async def test_cancel_token_lifecycle() -> None:
    token = CancelToken()
    assert token.is_set() is False
    token.raise_if_set()

    token.set()
    assert token.is_set() is True
    with pytest.raises(asyncio.CancelledError):
        token.raise_if_set()


async def test_cancel_token_wait_unblocks_on_set() -> None:
    token = CancelToken()
    waiter = asyncio.create_task(token.wait())
    await asyncio.sleep(0)
    assert waiter.done() is False
    token.set()
    await asyncio.wait_for(waiter, timeout=1.0)


# ---- ToolContext ----------------------------------------------------------


def test_tool_context_requires_absolute_workspace(tmp_path: Path) -> None:
    with pytest.raises(DomainValidationError, match="workspace_root"):
        ToolContext(
            run_id="run_1",
            conversation_id="conv_1",
            step=1,
            tool_call_id="call_1",
            workspace_root=Path("relative"),
            read_roots=(Path("relative"),),
            write_roots=(),
            cancel_token=CancelToken(),
            config=ToolRuntimeConfig(),
        )


def test_tool_context_rejects_naive_deadline(tmp_path: Path) -> None:
    with pytest.raises(DomainValidationError, match="deadline_at"):
        make_tool_context(tmp_path, deadline_at=datetime(2026, 11, 11, 12, 0))


def test_tool_context_remaining_seconds(tmp_path: Path) -> None:
    now = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)
    ctx = make_tool_context(tmp_path, deadline_at=now + timedelta(seconds=30))
    assert ctx.remaining_seconds(now) == pytest.approx(30.0)


def test_tool_context_without_deadline_returns_none(tmp_path: Path) -> None:
    ctx = make_tool_context(tmp_path)
    assert ctx.remaining_seconds(datetime(2026, 11, 11, 12, 0, tzinfo=UTC)) is None


def test_tool_context_is_frozen(tmp_path: Path) -> None:
    ctx = make_tool_context(tmp_path)
    with pytest.raises((AttributeError, TypeError)):
        ctx.step = 2  # type: ignore[misc]


def test_tool_context_rejects_empty_ids(tmp_path: Path) -> None:
    with pytest.raises(DomainValidationError):
        ToolContext(
            run_id="",
            conversation_id="conv_1",
            step=0,
            tool_call_id="call_1",
            workspace_root=tmp_path,
            read_roots=(tmp_path,),
            write_roots=(),
            cancel_token=CancelToken(),
            config=ToolRuntimeConfig(),
        )


def test_tool_runtime_config_rejects_non_positive() -> None:
    with pytest.raises(DomainValidationError):
        ToolRuntimeConfig(default_timeout_seconds=0)
    with pytest.raises(DomainValidationError):
        ToolRuntimeConfig(max_output_bytes=0)


# ---- PolicyContext --------------------------------------------------------


def test_policy_context_has_grant_for_matching_digest(tmp_path: Path) -> None:
    ctx = PolicyContext(
        run_id="run_test",
        step=1,
        workspace_root=tmp_path,
        declared_risk=Risk.LOW,
        declared_side_effect=SideEffect.NONE,
        normalized_args={"path": "a.py"},
        args_digest=stable_digest({"path": "a.py"}),
        sandbox_available=False,
        grants=(make_approval(tool_call_id="call_1"),),
    )
    assert ctx.has_grant_for("call_1") is True
    assert ctx.has_grant_for("call_2") is False


def test_policy_context_grant_is_invalidated_by_argument_change(tmp_path: Path) -> None:
    changed = PolicyContext(
        run_id="run_test",
        step=1,
        workspace_root=tmp_path,
        declared_risk=Risk.LOW,
        declared_side_effect=SideEffect.NONE,
        normalized_args={"path": "b.py"},
        args_digest=stable_digest({"path": "b.py"}),
        sandbox_available=False,
        grants=(make_approval(tool_call_id="call_1", args={"path": "a.py"}),),
    )
    assert changed.has_grant_for("call_1") is False


def test_policy_context_rejects_bad_digest(tmp_path: Path) -> None:
    with pytest.raises(DomainValidationError, match="args_digest"):
        PolicyContext(
            run_id="run_test",
            step=1,
            workspace_root=tmp_path,
            declared_risk=Risk.LOW,
            declared_side_effect=SideEffect.NONE,
            normalized_args={},
            args_digest="not-a-digest",
            sandbox_available=False,
        )


def test_policy_context_rejects_string_risk(tmp_path: Path) -> None:
    with pytest.raises(DomainValidationError):
        PolicyContext(
            run_id="run_test",
            step=1,
            workspace_root=tmp_path,
            declared_risk="low",  # type: ignore[arg-type]
            declared_side_effect=SideEffect.NONE,
            normalized_args={},
            args_digest=stable_digest({}),
            sandbox_available=False,
        )


def test_approval_requires_sha256_digest() -> None:
    with pytest.raises(DomainValidationError):
        Approval(
            approval_id="appr_1",
            run_id="run_1",
            tool_call_id="call_1",
            args_digest="deadbeef",
            scope="once",
            granted_at="2026-11-11T06:30:00+00:00",
        )


# ---- EventSink Protocol ---------------------------------------------------


class _RecordingSink:
    def __init__(self) -> None:
        self.events: list[RuntimeEvent] = []

    def emit(self, event: RuntimeEvent) -> None:
        self.events.append(event)


def test_recording_sink_satisfies_protocol() -> None:
    sink = _RecordingSink()
    assert isinstance(sink, EventSink)
    sink.emit(make_event())
    assert len(sink.events) == 1
