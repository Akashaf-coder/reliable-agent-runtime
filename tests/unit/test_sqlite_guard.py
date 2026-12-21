"""M4-T4：SqliteConversationGuard —— 租约、心跳续租与释放。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.domain.protocols import ConversationGuard
from reliable_agent.domain.state import ConversationBusyError, LeaseLostError
from reliable_agent.infrastructure.persistence import (
    SqliteConversationGuard,
    SqlitePersistence,
)

CONV = "conv_1"
H1 = "run_1:123:nonce_a"
H2 = "run_2:456:nonce_b"


class _Clock:
    def __init__(self, value: float = 1000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


async def _persistence(tmp_path: Path, clock: _Clock | None = None) -> SqlitePersistence:
    persistence = SqlitePersistence(
        tmp_path / "state.db", now=clock or _Clock(), pid_alive=lambda pid: True
    )
    await persistence.initialize()
    return persistence


def test_guard_satisfies_protocol(tmp_path: Path) -> None:
    persistence = SqlitePersistence(tmp_path / "state.db")
    assert isinstance(SqliteConversationGuard(persistence), ConversationGuard)


async def test_acquire_and_release_roundtrip(tmp_path: Path) -> None:
    persistence = await _persistence(tmp_path)
    guard = SqliteConversationGuard(persistence)

    await guard.acquire(CONV, H1)
    assert await persistence.lease_holder(CONV) == H1

    await guard.release(CONV, H1)
    assert await persistence.lease_holder(CONV) is None


async def test_second_holder_is_rejected_fail_closed(tmp_path: Path) -> None:
    persistence = await _persistence(tmp_path)
    guard = SqliteConversationGuard(persistence)
    await guard.acquire(CONV, H1)

    with pytest.raises(ConversationBusyError) as excinfo:
        await guard.acquire(CONV, H2)

    assert excinfo.value.holder == H1
    assert await persistence.lease_holder(CONV) == H1
    await guard.release(CONV, H1)
    await guard.acquire(CONV, H2)
    assert await persistence.lease_holder(CONV) == H2
    await guard.release(CONV, H2)


async def test_same_holder_reacquire_is_idempotent(tmp_path: Path) -> None:
    persistence = await _persistence(tmp_path)
    guard = SqliteConversationGuard(persistence)

    await guard.acquire(CONV, H1)
    await guard.acquire(CONV, H1)

    assert await persistence.lease_holder(CONV) == H1
    await guard.release(CONV, H1)
    assert await persistence.lease_holder(CONV) is None


async def test_assert_held_and_lost_lease(tmp_path: Path) -> None:
    persistence = await _persistence(tmp_path)
    guard = SqliteConversationGuard(persistence)
    await guard.acquire(CONV, H1)

    guard.assert_held(CONV, H1)
    await persistence.release_lease(CONV, H1)  # 外部释放/租约被抢
    with pytest.raises(LeaseLostError):
        guard.assert_held(CONV, H1)
    await guard.release(CONV, H1)  # 幂等，不报错


async def test_release_by_other_holder_does_not_clear_lease(tmp_path: Path) -> None:
    persistence = await _persistence(tmp_path)
    guard = SqliteConversationGuard(persistence)
    await guard.acquire(CONV, H1)

    await guard.release(CONV, H2)

    assert await persistence.lease_holder(CONV) == H1
    await guard.release(CONV, H1)


async def test_heartbeat_renews_lease_after_original_ttl(tmp_path: Path) -> None:
    clock = _Clock()
    persistence = await _persistence(tmp_path, clock)
    guard = SqliteConversationGuard(persistence, ttl_seconds=10.0, heartbeat_interval_seconds=0.01)
    await guard.acquire(CONV, H1)

    clock.value = 1007.0  # 仍在原 TTL 内；让心跳在此刻续租（expires = 1017）
    await asyncio.sleep(0.05)
    clock.value = 1015.0  # 已超过原 TTL(1010)，但在续租后的 TTL 内

    assert await persistence.lease_holder(CONV) == H1
    guard.assert_held(CONV, H1)
    await guard.release(CONV, H1)
    assert await persistence.lease_holder(CONV) is None


async def test_heartbeat_stops_when_lease_is_lost(tmp_path: Path) -> None:
    persistence = await _persistence(tmp_path)
    guard = SqliteConversationGuard(persistence, ttl_seconds=10.0, heartbeat_interval_seconds=0.01)
    await guard.acquire(CONV, H1)
    await persistence.release_lease(CONV, H1)

    await asyncio.sleep(0.05)  # 心跳遇到 LeaseLostError 后应安静结束
    await guard.release(CONV, H1)
    assert await persistence.lease_holder(CONV) is None


async def test_guard_validates_ttl_and_heartbeat(tmp_path: Path) -> None:
    persistence = SqlitePersistence(tmp_path / "state.db")
    with pytest.raises(DomainValidationError):
        SqliteConversationGuard(persistence, ttl_seconds=0)
    with pytest.raises(DomainValidationError):
        SqliteConversationGuard(persistence, ttl_seconds=10, heartbeat_interval_seconds=10)
    guard = SqliteConversationGuard(persistence)
    with pytest.raises(DomainValidationError):
        await guard.acquire("", H1)
    with pytest.raises(DomainValidationError):
        await guard.acquire(CONV, "")
    with pytest.raises(DomainValidationError):
        guard.assert_held(CONV, "")
