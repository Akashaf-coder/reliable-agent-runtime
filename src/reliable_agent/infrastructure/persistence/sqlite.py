"""SQLite Persistence 核心（M4-T3，ADR-0008 §1–§3）。

已实现：`load`、原子 `commit(state, expected_version, events, holder=...)`、
`append_events`、租约的底层读写（acquire / renew / release / lease_holder）。
`commit` 在一个 `BEGIN IMMEDIATE` 事务内先校验租约与乐观版本，再写状态、
整表替换消息、追加事件；任何失败都会回滚全部写入。

T4 继续补齐：`SqliteConversationGuard`（心跳/判活）、tool claim / complete / reclaim、
审批记录的存取。
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from reliable_agent.domain.errors import DomainValidationError, PersistenceError, VersionConflict
from reliable_agent.domain.events import RuntimeEvent
from reliable_agent.domain.messages import Message, Role
from reliable_agent.domain.state import (
    ConversationBusyError,
    ConversationState,
    LeaseLostError,
    RunStatus,
)
from reliable_agent.infrastructure.persistence.database import SqliteDatabase

_ROLE_VALUES = frozenset({"system", "user", "assistant", "tool"})


def _default_pid_alive(pid: int) -> bool:
    """本机 PID 是否仍活着（ADR-0008：租约判活依赖本机 PID，跨主机不适用）。"""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _holder_pid(holder: str) -> int | None:
    """解析 `<run_id>:<pid>:<nonce>` 中的 pid；格式不符返回 None。"""
    parts = holder.rsplit(":", 2)
    if len(parts) != 3:
        return None
    try:
        pid = int(parts[1])
    except ValueError:
        return None
    return pid if pid > 0 else None


class SqlitePersistence:
    """SQLite 实现；每个方法一条短连接、一个事务。"""

    def __init__(
        self,
        database: SqliteDatabase | str | Path,
        *,
        now: Callable[[], float] | None = None,
        pid_alive: Callable[[int], bool] | None = None,
    ) -> None:
        self._database = (
            database if isinstance(database, SqliteDatabase) else SqliteDatabase(database)
        )
        self._now = now or time.time
        self._pid_alive = pid_alive or _default_pid_alive

    @property
    def database(self) -> SqliteDatabase:
        return self._database

    async def initialize(self) -> int:
        """创建/迁移 schema；幂等。"""
        return await self._database.initialize()

    # ---- 读 ---------------------------------------------------------------

    async def load(self, conversation_id: str) -> ConversationState | None:
        return await asyncio.to_thread(self._load_sync, conversation_id)

    def _load_sync(self, conversation_id: str) -> ConversationState | None:
        connection = self._database.connect()
        try:
            conversation = connection.execute(
                "SELECT current_run_id FROM conversation WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            if conversation is None:
                return None
            run_id = str(conversation["current_run_id"])
            run = connection.execute(
                "SELECT * FROM run_state WHERE run_id = ?", (run_id,)
            ).fetchone()
            if run is None:
                raise PersistenceError(
                    f"会话 {conversation_id!r} 的 current_run_id={run_id!r} 在 run_state 中不存在"
                )

            messages: list[Message] = []
            rows = connection.execute(
                "SELECT * FROM message WHERE conversation_id = ? ORDER BY seq",
                (conversation_id,),
            ).fetchall()
            for row in rows:
                role = str(row["role"])
                if role not in _ROLE_VALUES:
                    raise PersistenceError(f"消息 {row['id']!r} 的 role 非法: {role!r}")
                metadata = _json_object(row["metadata_json"], f"message {row['id']} metadata")
                messages.append(
                    Message(
                        id=str(row["id"]),
                        role=cast(Role, role),
                        content=str(row["content"]),
                        created_at=str(row["created_at"]),
                        tool_call_id=row["tool_call_id"],
                        metadata=metadata,
                    )
                )

            try:
                status = RunStatus(str(run["status"]))
            except ValueError as exc:
                raise PersistenceError(
                    f"run_state {run_id!r} 的 status 非法: {run['status']!r}"
                ) from exc
            facts = _json_object(run["facts_json"], f"run_state {run_id} facts")
            return ConversationState(
                conversation_id=str(conversation_id),
                run_id=run_id,
                status=status,
                messages=messages,
                step=int(run["step"]),
                pending_approval=run["pending_approval"],
                summary=run["summary"],
                facts=facts,
                version=int(run["version"]),
            )
        finally:
            connection.close()

    # ---- 写 ---------------------------------------------------------------

    async def commit(
        self,
        state: ConversationState,
        expected_version: int,
        events: Sequence[RuntimeEvent],
        *,
        holder: str,
    ) -> int:
        """原子提交状态、消息与事件；返回新版本号。

        fencing 与版本校验发生在同一事务内、任何写入之前；失败抛
        `LeaseLostError` / `VersionConflict`，不留下部分写入。
        """
        return await asyncio.to_thread(self._commit_sync, state, expected_version, events, holder)

    def _commit_sync(
        self,
        state: ConversationState,
        expected_version: int,
        events: Sequence[RuntimeEvent],
        holder: str,
    ) -> int:
        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._require_lease(connection, state.conversation_id, holder)

            conversation = connection.execute(
                "SELECT current_run_id FROM conversation WHERE conversation_id = ?",
                (state.conversation_id,),
            ).fetchone()
            if conversation is None:
                actual_version = 0
            else:
                current_run_id = str(conversation["current_run_id"])
                if current_run_id != state.run_id:
                    raise PersistenceError(
                        f"会话 {state.conversation_id!r} 当前 run 是 {current_run_id!r}，"
                        f"不能以 run_id={state.run_id!r} 提交"
                    )
                row = connection.execute(
                    "SELECT version FROM run_state WHERE run_id = ?", (state.run_id,)
                ).fetchone()
                if row is None:
                    raise PersistenceError(
                        f"会话 {state.conversation_id!r} 缺少 run_state {state.run_id!r}"
                    )
                actual_version = int(row["version"])

            if actual_version != expected_version:
                raise VersionConflict(state.conversation_id, expected_version, actual_version)

            new_version = expected_version + 1
            updated_at = _iso_now()
            if conversation is None:
                connection.execute(
                    "INSERT INTO conversation "
                    "(conversation_id, current_run_id, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (state.conversation_id, state.run_id, updated_at, updated_at),
                )
                connection.execute(
                    "INSERT INTO run_state "
                    "(run_id, conversation_id, status, step, pending_approval, "
                    "summary, facts_json, version, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        state.run_id,
                        state.conversation_id,
                        state.status.value,
                        state.step,
                        state.pending_approval,
                        state.summary,
                        _json_dump(state.facts),
                        new_version,
                        updated_at,
                    ),
                )
            else:
                connection.execute(
                    "UPDATE run_state SET status = ?, step = ?, pending_approval = ?, summary = ?, "
                    "facts_json = ?, version = ?, updated_at = ? WHERE run_id = ?",
                    (
                        state.status.value,
                        state.step,
                        state.pending_approval,
                        state.summary,
                        _json_dump(state.facts),
                        new_version,
                        updated_at,
                        state.run_id,
                    ),
                )
                connection.execute(
                    "UPDATE conversation SET updated_at = ? WHERE conversation_id = ?",
                    (updated_at, state.conversation_id),
                )

            # 整表替换当前会话的消息，保证 (conversation_id, seq) 与 state.messages 一致。
            connection.execute(
                "DELETE FROM message WHERE conversation_id = ?", (state.conversation_id,)
            )
            for seq, message in enumerate(state.messages):
                connection.execute(
                    "INSERT INTO message (id, conversation_id, seq, role, content, created_at, "
                    "tool_call_id, metadata_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        message.id,
                        state.conversation_id,
                        seq,
                        message.role,
                        message.content,
                        message.created_at,
                        message.tool_call_id,
                        _json_dump(message.metadata),
                    ),
                )

            self._insert_events(connection, events)
            connection.execute("COMMIT")
            return new_version
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    async def append_events(self, events: Sequence[RuntimeEvent]) -> None:
        """仅遥测：追加事件，不做版本/租约校验，不改变会话状态。"""
        if not events:
            return
        await asyncio.to_thread(self._append_events_sync, events)

    def _append_events_sync(self, events: Sequence[RuntimeEvent]) -> None:
        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._insert_events(connection, events)
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    @staticmethod
    def _insert_events(connection: sqlite3.Connection, events: Sequence[RuntimeEvent]) -> None:
        for event in events:
            connection.execute(
                "INSERT INTO event (event_id, conversation_id, run_id, event_type, timestamp, "
                "step_id, tool_call_id, model_request_id, status, duration_ms, error_code, "
                "attributes_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event.event_id,
                    event.conversation_id,
                    event.run_id,
                    event.event_type.value,
                    event.timestamp,
                    event.step_id,
                    event.tool_call_id,
                    event.model_request_id,
                    event.status,
                    event.duration_ms,
                    event.error_code.value if event.error_code is not None else None,
                    _json_dump(event.attributes),
                ),
            )

    # ---- 租约底层读写（T4 在其上实现 SqliteConversationGuard）----------------

    async def acquire_lease(
        self, conversation_id: str, holder: str, *, ttl_seconds: float = 300.0
    ) -> None:
        self._validate_lease_args(holder, ttl_seconds)
        await asyncio.to_thread(self._acquire_lease_sync, conversation_id, holder, ttl_seconds)

    def _acquire_lease_sync(self, conversation_id: str, holder: str, ttl_seconds: float) -> None:
        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            now = self._now()
            row = connection.execute(
                "SELECT holder, expires_at FROM conversation_turn_lease WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            if row is not None and str(row["holder"]) != holder and float(row["expires_at"]) > now:
                old_holder = str(row["holder"])
                if not self._holder_is_dead(old_holder):
                    raise ConversationBusyError(conversation_id, old_holder)
            if row is None:
                connection.execute(
                    "INSERT INTO conversation_turn_lease "
                    "(conversation_id, holder, acquired_at, expires_at) "
                    "VALUES (?, ?, ?, ?)",
                    (conversation_id, holder, now, now + ttl_seconds),
                )
            else:
                connection.execute(
                    "UPDATE conversation_turn_lease "
                    "SET holder = ?, acquired_at = ?, expires_at = ? "
                    "WHERE conversation_id = ?",
                    (holder, now, now + ttl_seconds, conversation_id),
                )
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    async def renew_lease(
        self, conversation_id: str, holder: str, *, ttl_seconds: float = 300.0
    ) -> None:
        self._validate_lease_args(holder, ttl_seconds)
        await asyncio.to_thread(self._renew_lease_sync, conversation_id, holder, ttl_seconds)

    def _renew_lease_sync(self, conversation_id: str, holder: str, ttl_seconds: float) -> None:
        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT holder, expires_at FROM conversation_turn_lease WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            now = self._now()
            if row is None or str(row["holder"]) != holder or float(row["expires_at"]) <= now:
                raise LeaseLostError(conversation_id, holder)
            connection.execute(
                "UPDATE conversation_turn_lease SET expires_at = ? WHERE conversation_id = ?",
                (now + ttl_seconds, conversation_id),
            )
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    async def release_lease(self, conversation_id: str, holder: str) -> None:
        if not holder:
            raise DomainValidationError("holder 不能为空")
        await asyncio.to_thread(self._release_lease_sync, conversation_id, holder)

    def _release_lease_sync(self, conversation_id: str, holder: str) -> None:
        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            # 只删除自己持有的租约；别人的租约绝不能被误释放。
            connection.execute(
                "DELETE FROM conversation_turn_lease WHERE conversation_id = ? AND holder = ?",
                (conversation_id, holder),
            )
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    async def lease_holder(self, conversation_id: str) -> str | None:
        return await asyncio.to_thread(self._lease_holder_sync, conversation_id)

    def _lease_holder_sync(self, conversation_id: str) -> str | None:
        connection = self._database.connect()
        try:
            row = connection.execute(
                "SELECT holder, expires_at FROM conversation_turn_lease WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            if row is None or float(row["expires_at"]) <= self._now():
                return None
            return str(row["holder"])
        finally:
            connection.close()

    # ---- 内部辅助 ----------------------------------------------------------

    def _require_lease(
        self, connection: sqlite3.Connection, conversation_id: str, holder: str
    ) -> None:
        row = connection.execute(
            "SELECT holder, expires_at FROM conversation_turn_lease WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        if row is None or str(row["holder"]) != holder or float(row["expires_at"]) <= self._now():
            raise LeaseLostError(conversation_id, holder)

    def _holder_is_dead(self, holder: str) -> bool:
        pid = _holder_pid(holder)
        if pid is None:
            return False  # 无法解析视为活着：fail-closed
        return not self._pid_alive(pid)

    @staticmethod
    def _validate_lease_args(holder: str, ttl_seconds: float) -> None:
        if not holder:
            raise DomainValidationError("holder 不能为空")
        if not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise DomainValidationError("ttl_seconds 必须是有限正数")


def _iso_now() -> str:
    from reliable_agent.domain.ids import to_iso, utc_now

    return to_iso(utc_now())


def _jsonable(value: Any) -> Any:
    """递归把 MappingProxyType/元组等转成 JSON 可序列化的普通类型。"""
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _json_dump(value: Any) -> str:
    return json.dumps(_jsonable(value), ensure_ascii=False, sort_keys=True, default=str)


def _json_object(raw: Any, label: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise PersistenceError(f"{label} 不是合法 JSON") from exc
    if not isinstance(parsed, dict):
        raise PersistenceError(f"{label} 必须是 JSON object")
    return parsed
