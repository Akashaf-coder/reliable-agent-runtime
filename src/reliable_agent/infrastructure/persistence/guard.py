"""SQLite 会话租约 guard（M4-T4，ADR-0004 / ADR-0008）。

`SqliteConversationGuard` 实现 `ConversationGuard` 协议：获取时写
`conversation_turn_lease`（TTL 默认 300s），持有期间后台心跳续租；释放时取消
心跳并删除**自己的**租约行。第二个 holder 在租约有效且旧持有者进程仍活着时
fail-closed 抛 `ConversationBusyError`；过期或旧进程死亡的租约可被接管
（接管逻辑在 `SqlitePersistence.acquire_lease`）。
"""

from __future__ import annotations

import asyncio
import contextlib
import math

from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.domain.state import LeaseLostError
from reliable_agent.infrastructure.persistence.sqlite import SqlitePersistence


class SqliteConversationGuard:
    """基于 SQLite 租约表的跨进程会话互斥，带后台续租心跳。"""

    def __init__(
        self,
        persistence: SqlitePersistence,
        *,
        ttl_seconds: float = 300.0,
        heartbeat_interval_seconds: float | None = None,
    ) -> None:
        if not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise DomainValidationError("ttl_seconds 必须是有限正数")
        interval = (
            heartbeat_interval_seconds
            if heartbeat_interval_seconds is not None
            else ttl_seconds / 3
        )
        if not math.isfinite(interval) or interval <= 0 or interval >= ttl_seconds:
            raise DomainValidationError("heartbeat_interval_seconds 必须为正且小于 ttl_seconds")
        self._persistence = persistence
        self._ttl_seconds = ttl_seconds
        self._heartbeat_interval = interval
        self._renewers: dict[tuple[str, str], asyncio.Task[None]] = {}

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    async def acquire(self, conversation_id: str, holder: str) -> None:
        self._validate(conversation_id, holder)
        await self._persistence.acquire_lease(
            conversation_id, holder, ttl_seconds=self._ttl_seconds
        )
        key = (conversation_id, holder)
        task = self._renewers.get(key)
        if task is None or task.done():
            self._renewers[key] = asyncio.create_task(
                self._heartbeat(conversation_id, holder),
                name=f"rar-lease-{conversation_id}",
            )

    def assert_held(self, conversation_id: str, holder: str) -> None:
        self._validate(conversation_id, holder)
        self._persistence.assert_lease_held(conversation_id, holder)

    async def release(self, conversation_id: str, holder: str) -> None:
        self._validate(conversation_id, holder)
        await self._stop_heartbeat(conversation_id, holder)
        await self._persistence.release_lease(conversation_id, holder)

    async def _heartbeat(self, conversation_id: str, holder: str) -> None:
        try:
            while True:
                await asyncio.sleep(self._heartbeat_interval)
                await self._persistence.renew_lease(
                    conversation_id, holder, ttl_seconds=self._ttl_seconds
                )
        except asyncio.CancelledError:
            raise
        except LeaseLostError:
            # 租约已被接管/过期：停止续租；后续写入由持久化的 fencing 拒绝。
            return
        except Exception:
            # 心跳失败不能把异常泄漏成未处理任务；失去续租的后果由 fencing 兜底。
            return

    async def _stop_heartbeat(self, conversation_id: str, holder: str) -> None:
        task = self._renewers.pop((conversation_id, holder), None)
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def aclose(self) -> None:
        """取消所有尚未停止的心跳任务（不删除租约行，租约由 TTL 过期）。"""
        tasks = list(self._renewers.values())
        self._renewers.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    @staticmethod
    def _validate(conversation_id: str, holder: str) -> None:
        if not conversation_id:
            raise DomainValidationError("conversation_id 不能为空")
        if not holder:
            raise DomainValidationError("holder 不能为空")
