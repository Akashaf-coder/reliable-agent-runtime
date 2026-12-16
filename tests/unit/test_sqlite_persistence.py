"""M4-T3：SqlitePersistence 核心 —— load / commit / append_events / 版本与 fencing。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from reliable_agent.domain.errors import ErrorCode, PersistenceError, VersionConflict
from reliable_agent.domain.events import EventType, RuntimeEvent
from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.domain.messages import Message
from reliable_agent.domain.state import (
    ConversationBusyError,
    ConversationState,
    LeaseLostError,
    RunStatus,
)
from reliable_agent.infrastructure.persistence import SqlitePersistence

CONV = "conv_1"
RUN = "run_1"
HOLDER = "run_1:123:nonce"


class _Clock:
    def __init__(self, value: float = 1000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


def _msg(
    role: str,
    content: str,
    *,
    message_id: str,
    tool_call_id: str | None = None,
    metadata: dict[str, object] | None = None,
) -> Message:
    return Message(
        id=message_id,
        role=role,  # type: ignore[arg-type]
        content=content,
        created_at=to_iso(utc_now()),
        tool_call_id=tool_call_id,
        metadata=metadata or {},
    )


def _state() -> ConversationState:
    state = ConversationState(conversation_id=CONV, run_id=RUN)
    state.start()
    state.begin_step()
    state.append_message(_msg("user", "问题", message_id="m1"))
    state.append_message(
        _msg(
            "assistant",
            "",
            message_id="m2",
            metadata={
                "tool_calls": [{"id": "c1", "name": "read_file", "arguments": {"path": "a"}}]
            },
        )
    )
    state.append_message(
        _msg(
            "tool",
            '{"status":"success"}',
            message_id="m3",
            tool_call_id="c1",
            metadata={"status": "success"},
        )
    )
    state.record_fact("goal", "修复登录")
    state.wait_for_approval("appr_1")
    state.summary = "部分摘要"
    return state


def _event(
    event_id: str = "evt_1",
    event_type: EventType = EventType.RUN_STARTED,
    **kwargs: object,
) -> RuntimeEvent:
    return RuntimeEvent(
        event_id=event_id,
        event_type=event_type,
        timestamp=to_iso(utc_now()),
        conversation_id=CONV,
        run_id=RUN,
        **kwargs,  # type: ignore[arg-type]
    )


async def _open(
    tmp_path: Path,
    *,
    clock: _Clock | None = None,
    pid_alive: object | None = None,
) -> SqlitePersistence:
    clock = clock or _Clock()
    alive = pid_alive if pid_alive is not None else (lambda pid: True)
    persistence = SqlitePersistence(
        tmp_path / "state.db",
        now=clock,
        pid_alive=alive,  # type: ignore[arg-type]
    )
    await persistence.initialize()
    return persistence


def _rows(path: Path, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        return list(connection.execute(sql, params).fetchall())
    finally:
        connection.close()


async def test_load_missing_conversation_returns_none(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)

    assert await persistence.load("conv_nope") is None


async def test_commit_roundtrip_preserves_full_state_and_events(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    await persistence.acquire_lease(CONV, HOLDER)
    state = _state()
    events = [
        _event(
            event_type=EventType.MODEL_REQUESTED,
            step_id=2,
            tool_call_id="c1",
            model_request_id="req_1",
            status="ok",
            duration_ms=14,
            error_code=ErrorCode.RATE_LIMITED,
            attributes={"nested": {"x": 1}, "names": ["a", "b"]},
        ),
        _event("evt_2", EventType.MODEL_RESPONDED, status="ok"),
    ]

    new_version = await persistence.commit(state, state.version, events, holder=HOLDER)

    assert new_version == 1
    state.version = new_version
    loaded = await persistence.load(CONV)
    assert loaded is not None
    assert loaded.conversation_id == CONV
    assert loaded.run_id == RUN
    assert loaded.status is RunStatus.WAITING_APPROVAL
    assert loaded.step == 1
    assert loaded.pending_approval == "appr_1"
    assert loaded.summary == "部分摘要"
    assert loaded.facts == {"goal": "修复登录"}
    assert loaded.version == 1
    assert [m.id for m in loaded.messages] == ["m1", "m2", "m3"]
    assert loaded.messages[1].metadata["tool_calls"][0]["id"] == "c1"
    assert loaded.messages[2].tool_call_id == "c1"
    assert loaded.messages == state.messages

    path = tmp_path / "state.db"
    event_rows = _rows(path, "SELECT * FROM event ORDER BY seq")
    assert [row["event_id"] for row in event_rows] == ["evt_1", "evt_2"]
    first = event_rows[0]
    assert first["event_type"] == "model.requested"
    assert first["step_id"] == 2
    assert first["tool_call_id"] == "c1"
    assert first["model_request_id"] == "req_1"
    assert first["status"] == "ok"
    assert first["duration_ms"] == 14
    assert first["error_code"] == "rate_limited"
    assert json_attr(first["attributes_json"]) == {
        "names": ["a", "b"],
        "nested": {"x": 1},
    }
    message_rows = _rows(path, "SELECT seq, role, metadata_json FROM message ORDER BY seq")
    assert [row["seq"] for row in message_rows] == [0, 1, 2]


def json_attr(raw: str) -> object:
    import json

    return json.loads(raw)


async def test_first_commit_requires_expected_version_zero(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    await persistence.acquire_lease(CONV, HOLDER)
    state = _state()

    with pytest.raises(VersionConflict) as excinfo:
        await persistence.commit(state, 5, [], holder=HOLDER)

    assert excinfo.value.conversation_id == CONV
    assert excinfo.value.expected_version == 5
    assert excinfo.value.actual_version == 0
    assert await persistence.load(CONV) is None
    assert _rows(tmp_path / "state.db", "SELECT COUNT(*) AS n FROM conversation")[0]["n"] == 0


async def test_commit_without_or_with_wrong_lease_is_rejected(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    state = _state()

    with pytest.raises(LeaseLostError):
        await persistence.commit(state, 0, [_event()], holder=HOLDER)
    assert await persistence.load(CONV) is None

    await persistence.acquire_lease(CONV, HOLDER)
    with pytest.raises(LeaseLostError):
        await persistence.commit(state, 0, [_event()], holder="other_holder")
    assert await persistence.load(CONV) is None
    assert _rows(tmp_path / "state.db", "SELECT COUNT(*) AS n FROM event")[0]["n"] == 0


async def test_expired_lease_rejects_commit(tmp_path: Path) -> None:
    clock = _Clock()
    persistence = await _open(tmp_path, clock=clock)
    await persistence.acquire_lease(CONV, HOLDER, ttl_seconds=10)
    state = _state()
    clock.value = 1011.0

    with pytest.raises(LeaseLostError):
        await persistence.commit(state, 0, [_event()], holder=HOLDER)

    assert await persistence.load(CONV) is None
    await persistence.acquire_lease(CONV, HOLDER)
    assert await persistence.commit(state, 0, [_event()], holder=HOLDER) == 1


async def test_version_conflict_does_not_modify_state(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    await persistence.acquire_lease(CONV, HOLDER)
    state = _state()
    first_version = await persistence.commit(state, 0, [_event("evt_1")], holder=HOLDER)
    state.version = first_version

    state.append_message(_msg("user", "新消息", message_id="m4"))
    with pytest.raises(VersionConflict) as excinfo:
        await persistence.commit(state, 0, [_event("evt_2")], holder=HOLDER)

    assert excinfo.value.actual_version == 1
    loaded = await persistence.load(CONV)
    assert loaded is not None
    assert loaded.version == 1
    assert [m.id for m in loaded.messages] == ["m1", "m2", "m3"]
    assert _rows(tmp_path / "state.db", "SELECT COUNT(*) AS n FROM event")[0]["n"] == 1

    second_version = await persistence.commit(state, 1, [_event("evt_2")], holder=HOLDER)
    loaded = await persistence.load(CONV)
    assert loaded is not None
    assert second_version == 2
    assert loaded.version == 2
    assert [m.id for m in loaded.messages] == ["m1", "m2", "m3", "m4"]


async def test_commit_rolls_back_everything_when_event_insert_fails(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    await persistence.acquire_lease(CONV, HOLDER)
    state = _state()
    state.version = await persistence.commit(state, 0, [_event("evt_1")], holder=HOLDER)
    before = await persistence.load(CONV)

    state.append_message(_msg("user", "不该被写入的消息", message_id="m4"))
    state.record_fact("changed", True)
    with pytest.raises(sqlite3.IntegrityError):
        await persistence.commit(state, state.version, [_event("evt_1")], holder=HOLDER)

    after = await persistence.load(CONV)
    assert after is not None and before is not None
    assert after.version == 1
    assert after.facts == before.facts
    assert [m.id for m in after.messages] == ["m1", "m2", "m3"]
    assert _rows(tmp_path / "state.db", "SELECT COUNT(*) AS n FROM event")[0]["n"] == 1


async def test_append_events_is_telemetry_without_lease_or_version(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)

    await persistence.append_events(
        [_event("evt_tele", EventType.CONTEXT_COMPACTED, attributes={"after_tokens": 10})]
    )

    assert await persistence.load(CONV) is None
    rows = _rows(tmp_path / "state.db", "SELECT event_id, event_type FROM event")
    assert [(row["event_id"], row["event_type"]) for row in rows] == [
        ("evt_tele", "context.compacted")
    ]
    await persistence.append_events([])  # no-op
    assert _rows(tmp_path / "state.db", "SELECT COUNT(*) AS n FROM event")[0]["n"] == 1


async def test_initialize_again_keeps_existing_data(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    await persistence.acquire_lease(CONV, HOLDER)
    state = _state()
    state.version = await persistence.commit(state, 0, [_event()], holder=HOLDER)

    assert await persistence.initialize() == 1

    loaded = await persistence.load(CONV)
    assert loaded is not None
    assert loaded.messages == state.messages
    assert loaded.version == 1


async def test_lease_lifecycle_and_busy_holder(tmp_path: Path) -> None:
    clock = _Clock()
    persistence = await _open(tmp_path, clock=clock)
    holder1 = "run_1:123:nonce_a"
    holder2 = "run_2:456:nonce_b"

    await persistence.acquire_lease(CONV, holder1, ttl_seconds=10)
    assert await persistence.lease_holder(CONV) == holder1

    with pytest.raises(ConversationBusyError) as excinfo:
        await persistence.acquire_lease(CONV, holder2, ttl_seconds=10)
    assert excinfo.value.holder == holder1

    await persistence.renew_lease(CONV, holder1, ttl_seconds=30)
    clock.value = 1015.0  # 原 TTL 已过，但续租后仍有效
    assert await persistence.lease_holder(CONV) == holder1

    clock.value = 1031.0  # 续租后的 TTL 也过了
    assert await persistence.lease_holder(CONV) is None
    await persistence.acquire_lease(CONV, holder2, ttl_seconds=10)
    assert await persistence.lease_holder(CONV) == holder2

    # 非 holder 的 release 不能释放别人的租约
    await persistence.release_lease(CONV, holder1)
    assert await persistence.lease_holder(CONV) == holder2
    await persistence.release_lease(CONV, holder2)
    assert await persistence.lease_holder(CONV) is None


async def test_renew_lease_requires_matching_unexpired_holder(tmp_path: Path) -> None:
    clock = _Clock()
    persistence = await _open(tmp_path, clock=clock)
    await persistence.acquire_lease(CONV, "run_1:123:a", ttl_seconds=10)

    with pytest.raises(LeaseLostError):
        await persistence.renew_lease(CONV, "run_1:999:b")

    clock.value = 1011.0
    with pytest.raises(LeaseLostError):
        await persistence.renew_lease(CONV, "run_1:123:a")


async def test_dead_holder_process_allows_takeover(tmp_path: Path) -> None:
    persistence = await _open(tmp_path, pid_alive=lambda pid: False)
    holder1 = "run_1:123:nonce_a"
    holder2 = "run_2:456:nonce_b"
    await persistence.acquire_lease(CONV, holder1, ttl_seconds=300)

    # TTL 未过期，但旧 holder 的进程已死 → 可接管（ADR-0004/0008）
    await persistence.acquire_lease(CONV, holder2, ttl_seconds=300)

    assert await persistence.lease_holder(CONV) == holder2


async def test_corrupt_facts_json_is_reported_as_persistence_error(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    await persistence.acquire_lease(CONV, HOLDER)
    state = _state()
    await persistence.commit(state, 0, [], holder=HOLDER)
    connection = sqlite3.connect(tmp_path / "state.db")
    connection.execute("UPDATE run_state SET facts_json = 'not json'")
    connection.commit()
    connection.close()

    with pytest.raises(PersistenceError, match="facts"):
        await persistence.load(CONV)
