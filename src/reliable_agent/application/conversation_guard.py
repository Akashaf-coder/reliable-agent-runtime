"""内存版会话守卫（ADR-0004 §7）。

行为目标与 M4 的 SQLite 租约完全一致：同一会话同一时刻只有一个 holder，第二个请求
**fail-closed** 抛 `ConversationBusyError`，不排队、不降级。M4 只需替换实现，调用方不变。

并发说明：`acquire` / `release` 在"检查变更为空"的临界区里没有 `await`，因此在单事件
循环内是原子的；`asyncio.Lock` 只用于让意图显式，并在未来可能引入等待语义时留出位置。
"""

from __future__ import annotations

import asyncio

from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.domain.state import ConversationBusyError, LeaseLostError


class InMemoryConversationGuard:
    """进程内会话互斥（M1–M3）。跨进程无效，这是 M4 之前已声明的限制。"""

    __slots__ = ("_holders", "_mutex")

    def __init__(self) -> None:
        self._holders: dict[str, str] = {}
        self._mutex = asyncio.Lock()

    async def acquire(self, conversation_id: str, holder: str) -> None:
        """获取会话；已被其他 holder 占用时抛 `ConversationBusyError`。

        同一 holder 重复获取是幂等的（便于 resume 或嵌套调用），不会自我阻塞。
        """
        self._validate(conversation_id, holder)
        async with self._mutex:
            current = self._holders.get(conversation_id)
            if current is None:
                self._holders[conversation_id] = holder
                return
            if current == holder:
                return
        raise ConversationBusyError(conversation_id, current)

    def assert_held(self, conversation_id: str, holder: str) -> None:
        """fencing 检查点：holder 不再是当前持有者时抛 `LeaseLostError`。"""
        self._validate(conversation_id, holder)
        if self._holders.get(conversation_id) != holder:
            raise LeaseLostError(conversation_id, holder)

    async def release(self, conversation_id: str, holder: str) -> None:
        """释放会话；非持有者调用是安全的空操作（幂等），不会误释放他人的租约。"""
        self._validate(conversation_id, holder)
        async with self._mutex:
            if self._holders.get(conversation_id) == holder:
                del self._holders[conversation_id]

    def active_holder(self, conversation_id: str) -> str | None:
        """诊断用：当前持有者，没有则 None。"""
        return self._holders.get(conversation_id)

    @staticmethod
    def _validate(conversation_id: str, holder: str) -> None:
        if not conversation_id:
            raise DomainValidationError("conversation_id 不能为空")
        if not holder:
            raise DomainValidationError("holder 不能为空")
