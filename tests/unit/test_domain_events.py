"""事件契约（规范 §6.8）：字段、归属与不可变性。"""

from __future__ import annotations

import pytest

from reliable_agent.domain.errors import DomainValidationError, ErrorCode
from reliable_agent.domain.events import EventType, RuntimeEvent
from tests.factories import make_event


def test_event_roundtrip_fields() -> None:
    event = RuntimeEvent(
        event_id="evt_1",
        event_type=EventType.TOOL_COMPLETED,
        timestamp="2026-11-11T06:30:00+00:00",
        conversation_id="conv_1",
        run_id="run_1",
        step_id=2,
        tool_call_id="call_1",
        status="success",
        duration_ms=12,
        error_code=None,
        attributes={"bytes": 1024},
    )
    assert event.event_type is EventType.TOOL_COMPLETED
    assert event.duration_ms == 12
    assert event.attributes["bytes"] == 1024


def test_event_requires_conversation_or_run() -> None:
    with pytest.raises(DomainValidationError, match="conversation_id 与 run_id"):
        RuntimeEvent(
            event_id="evt_1",
            event_type=EventType.RUN_STARTED,
            timestamp="2026-11-11T06:30:00+00:00",
        )


def test_event_accepts_conversation_only() -> None:
    event = RuntimeEvent(
        event_id="evt_1",
        event_type=EventType.CONTEXT_COMPACTED,
        timestamp="2026-11-11T06:30:00+00:00",
        conversation_id="conv_1",
    )
    assert event.run_id is None


@pytest.mark.parametrize("duration_ms", [-1, 1.5])
def test_event_rejects_bad_duration(duration_ms: float) -> None:
    with pytest.raises(DomainValidationError):
        RuntimeEvent(
            event_id="evt_1",
            event_type=EventType.MODEL_RESPONDED,
            timestamp="2026-11-11T06:30:00+00:00",
            run_id="run_1",
            duration_ms=duration_ms,  # type: ignore[arg-type]
        )


def test_event_rejects_unknown_type() -> None:
    with pytest.raises(DomainValidationError):
        RuntimeEvent(
            event_id="evt_1",
            event_type="run.exploded",  # type: ignore[arg-type]
            timestamp="2026-11-11T06:30:00+00:00",
            run_id="run_1",
        )


def test_event_rejects_naive_timestamp() -> None:
    with pytest.raises(ValueError):
        RuntimeEvent(
            event_id="evt_1",
            event_type=EventType.RUN_STARTED,
            timestamp="2026-11-11T06:30:00",
            run_id="run_1",
        )


def test_event_attributes_are_frozen() -> None:
    event = make_event()
    with pytest.raises(TypeError):
        event.attributes["k"] = 1  # type: ignore[index]


def test_event_error_code_is_enum() -> None:
    event = make_event(EventType.RUN_FAILED, error_code=ErrorCode.TIMEOUT, duration_ms=1000)
    assert event.error_code is ErrorCode.TIMEOUT


def test_event_rejects_string_error_code() -> None:
    with pytest.raises(DomainValidationError):
        RuntimeEvent(
            event_id="evt_1",
            event_type=EventType.RUN_FAILED,
            timestamp="2026-11-11T06:30:00+00:00",
            run_id="run_1",
            error_code="timeout",  # type: ignore[arg-type]
        )
