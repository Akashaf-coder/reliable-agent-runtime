"""M4-T7：事件属性脱敏/截断与 RedactingEventSink。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from reliable_agent.application.event_sinks import InMemoryEventSink, RedactingEventSink
from reliable_agent.domain.events import EventType, RuntimeEvent
from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.domain.redaction import (
    DEFAULT_MAX_STRING_LENGTH,
    REDACTED,
    redact_event,
    redact_text,
    redact_value,
)
from reliable_agent.domain.state import ConversationState
from reliable_agent.infrastructure.persistence import SqlitePersistence


def _event(attributes: dict[str, object]) -> RuntimeEvent:
    return RuntimeEvent(
        event_id="evt_1",
        event_type=EventType.MODEL_RESPONDED,
        timestamp=to_iso(utc_now()),
        conversation_id="conv_1",
        run_id="run_1",
        attributes=attributes,
    )


def test_redact_text_replaces_patterns_and_truncates() -> None:
    assert "sk-1234567890" not in redact_text("key sk-1234567890 here")
    assert "Bearer abcdefgh" not in redact_text("Authorization: Bearer abcdefgh")
    assert "hunter2" not in redact_text("password=hunter2")
    assert "ghp_" not in redact_text("ghp_" + "a" * 30)

    long_text = "a" * (DEFAULT_MAX_STRING_LENGTH + 50)
    shortened = redact_text(long_text)
    assert len(shortened) <= DEFAULT_MAX_STRING_LENGTH
    assert shortened.endswith("…")


def test_redact_value_recurses_and_handles_sensitive_keys() -> None:
    value = {
        "api_key": "super-secret-value",
        "max_tool_output_tokens": 2000,
        "nested": {"password": "p", "normal": "keep", "list": ["Bearer abcdefgh"]},
        "before_tokens": 10,
    }

    safe = redact_value(value)

    assert safe["api_key"] == REDACTED
    assert safe["max_tool_output_tokens"] == 2000
    assert safe["nested"]["password"] == REDACTED
    assert safe["nested"]["normal"] == "keep"
    assert safe["nested"]["list"] == [REDACTED]
    assert safe["before_tokens"] == 10
    # 原结构不被改写
    assert value["api_key"] == "super-secret-value"


def test_redact_event_keeps_identity_and_redacts_attributes() -> None:
    event = RuntimeEvent(
        event_id="evt_1",
        event_type=EventType.MODEL_RESPONDED,
        timestamp=to_iso(utc_now()),
        conversation_id="conv_1",
        run_id="run_1",
        step_id=2,
        model_request_id="req_1",
        status="ok",
        duration_ms=12,
        attributes={"api_key": "sk-1234567890", "note": "password=x", "n": 1},
    )

    safe = redact_event(event)

    assert safe.event_id == event.event_id
    assert safe.event_type is event.event_type
    assert safe.timestamp == event.timestamp
    assert safe.step_id == 2 and safe.model_request_id == "req_1"
    assert safe.status == "ok" and safe.duration_ms == 12
    assert "sk-1234567890" not in str(dict(safe.attributes))
    assert "password=x" not in str(dict(safe.attributes))
    assert safe.attributes["n"] == 1
    assert isinstance(safe.attributes, type(event.attributes))


def test_redacting_event_sink_wraps_inner_sink() -> None:
    inner = InMemoryEventSink()
    sink = RedactingEventSink(inner, max_string_length=50)

    sink.emit(_event({"api_key": "sk-1234567890", "long": "x" * 100}))

    assert len(inner.events) == 1
    emitted = inner.events[0]
    assert emitted.attributes["api_key"] == REDACTED
    assert len(str(emitted.attributes["long"])) <= 50
    assert inner.events[0].event_id == "evt_1"


async def test_persistence_boundary_redacts_commit_and_append_events(tmp_path: Path) -> None:
    persistence = SqlitePersistence(tmp_path / "state.db")
    await persistence.initialize()
    await persistence.acquire_lease("conv_1", "holder_1", ttl_seconds=30)
    state = ConversationState(conversation_id="conv_1", run_id="run_1")
    state.start()
    state.version = await persistence.commit(
        state,
        0,
        [_event({"api_key": "sk-1234567890", "long": "x" * 800, "normal": "ok"})],
        holder="holder_1",
    )
    await persistence.append_events(
        [
            RuntimeEvent(
                event_id="evt_2",
                event_type=EventType.MODEL_REQUESTED,
                timestamp=to_iso(utc_now()),
                conversation_id="conv_1",
                run_id="run_1",
                attributes={"authorization": "Bearer abcdefghijklmnop"},
            )
        ]
    )

    connection = sqlite3.connect(tmp_path / "state.db")
    try:
        rows = connection.execute(
            "SELECT event_id, attributes_json FROM event ORDER BY seq"
        ).fetchall()
    finally:
        connection.close()
    assert len(rows) == 2
    first = json.loads(rows[0][1])
    assert first["api_key"] == REDACTED
    assert first["normal"] == "ok"
    assert "sk-1234567890" not in rows[0][1]
    assert len(first["long"]) <= DEFAULT_MAX_STRING_LENGTH
    second = json.loads(rows[1][1])
    assert second["authorization"] == REDACTED
    assert "abcdefghijklmnop" not in rows[1][1]
