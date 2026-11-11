"""会话守卫不变量（ADR-0004 §1、§2、§7）。"""

from __future__ import annotations

import asyncio

import pytest

from reliable_agent.application.conversation_guard import InMemoryConversationGuard
from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.domain.protocols import ConversationGuard
from reliable_agent.domain.state import ConversationBusyError, LeaseLostError

HOLDER_A = "run_a:1001:aaa"
HOLDER_B = "run_b:1002:bbb"


def test_guard_satisfies_protocol() -> None:
    assert isinstance(InMemoryConversationGuard(), ConversationGuard)


async def test_acquire_records_holder() -> None:
    guard = InMemoryConversationGuard()
    await guard.acquire("conv_1", HOLDER_A)
    assert guard.active_holder("conv_1") == HOLDER_A


async def test_second_holder_is_rejected_fail_closed() -> None:
    guard = InMemoryConversationGuard()
    await guard.acquire("conv_1", HOLDER_A)

    with pytest.raises(ConversationBusyError) as excinfo:
        await guard.acquire("conv_1", HOLDER_B)

    assert excinfo.value.conversation_id == "conv_1"
    assert excinfo.value.holder == HOLDER_A
    assert guard.active_holder("conv_1") == HOLDER_A


async def test_same_holder_reacquire_is_idempotent() -> None:
    guard = InMemoryConversationGuard()
    await guard.acquire("conv_1", HOLDER_A)
    await guard.acquire("conv_1", HOLDER_A)
    assert guard.active_holder("conv_1") == HOLDER_A


async def test_different_conversations_do_not_block_each_other() -> None:
    guard = InMemoryConversationGuard()
    await asyncio.gather(
        guard.acquire("conv_1", HOLDER_A),
        guard.acquire("conv_2", HOLDER_B),
    )
    assert guard.active_holder("conv_1") == HOLDER_A
    assert guard.active_holder("conv_2") == HOLDER_B


async def test_concurrent_acquire_admits_exactly_one() -> None:
    guard = InMemoryConversationGuard()
    results = await asyncio.gather(
        guard.acquire("conv_1", HOLDER_A),
        guard.acquire("conv_1", HOLDER_B),
        return_exceptions=True,
    )
    assert [type(item).__name__ for item in results].count("ConversationBusyError") == 1
    assert sum(1 for item in results if item is None) == 1


async def test_release_allows_next_holder() -> None:
    guard = InMemoryConversationGuard()
    await guard.acquire("conv_1", HOLDER_A)
    await guard.release("conv_1", HOLDER_A)
    assert guard.active_holder("conv_1") is None

    await guard.acquire("conv_1", HOLDER_B)
    assert guard.active_holder("conv_1") == HOLDER_B


async def test_release_by_non_owner_is_noop() -> None:
    guard = InMemoryConversationGuard()
    await guard.acquire("conv_1", HOLDER_A)
    await guard.release("conv_1", HOLDER_B)
    assert guard.active_holder("conv_1") == HOLDER_A


async def test_release_is_idempotent() -> None:
    guard = InMemoryConversationGuard()
    await guard.acquire("conv_1", HOLDER_A)
    await guard.release("conv_1", HOLDER_A)
    await guard.release("conv_1", HOLDER_A)


async def test_assert_held_passes_for_owner() -> None:
    guard = InMemoryConversationGuard()
    await guard.acquire("conv_1", HOLDER_A)
    guard.assert_held("conv_1", HOLDER_A)


async def test_assert_held_fails_after_losing_lease() -> None:
    guard = InMemoryConversationGuard()
    await guard.acquire("conv_1", HOLDER_A)
    await guard.release("conv_1", HOLDER_A)
    await guard.acquire("conv_1", HOLDER_B)

    with pytest.raises(LeaseLostError) as excinfo:
        guard.assert_held("conv_1", HOLDER_A)
    assert excinfo.value.holder == HOLDER_A


@pytest.mark.parametrize(
    ("conversation_id", "holder"),
    [("", HOLDER_A), ("conv_1", "")],
)
async def test_acquire_rejects_empty_arguments(conversation_id: str, holder: str) -> None:
    guard = InMemoryConversationGuard()
    with pytest.raises(DomainValidationError):
        await guard.acquire(conversation_id, holder)
