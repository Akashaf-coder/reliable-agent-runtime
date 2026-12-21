"""只读运行查看器（M4-T7，ADR-0008 §6）。

`RunViewer` 只从 SQLite 读取 `conversation` / `run_state` / `event` / `tool_call` /
`approval` 表，**不修改任何状态**，供 CLI `rar runs list/show` 与 `--json` 输出使用。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reliable_agent.domain.errors import PersistenceError
from reliable_agent.infrastructure.persistence.database import SqliteDatabase

_SUMMARY_COLUMNS = (
    "c.conversation_id AS conversation_id, c.current_run_id AS run_id, r.status AS status, "
    "r.step AS step, r.updated_at AS updated_at, r.pending_approval AS pending_approval, "
    "(SELECT COUNT(*) FROM event e WHERE e.run_id = r.run_id OR "
    "(e.run_id IS NULL AND e.conversation_id = c.conversation_id)) AS event_count, "
    "(SELECT COUNT(*) FROM tool_call t WHERE t.run_id = r.run_id) AS tool_call_count, "
    "(SELECT COUNT(*) FROM approval a WHERE a.run_id = r.run_id) AS approval_count, "
    "(SELECT e2.event_type FROM event e2 WHERE e2.run_id = r.run_id OR "
    "(e2.run_id IS NULL AND e2.conversation_id = c.conversation_id) "
    "ORDER BY e2.seq DESC LIMIT 1) AS last_event"
)


@dataclass(frozen=True, slots=True)
class RunSummary:
    run_id: str
    conversation_id: str
    status: str
    step: int
    updated_at: str
    pending_approval: str | None
    event_count: int
    tool_call_count: int
    approval_count: int
    last_event: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "conversation_id": self.conversation_id,
            "status": self.status,
            "step": self.step,
            "updated_at": self.updated_at,
            "pending_approval": self.pending_approval,
            "event_count": self.event_count,
            "tool_call_count": self.tool_call_count,
            "approval_count": self.approval_count,
            "last_event": self.last_event,
        }


@dataclass(frozen=True, slots=True)
class EventView:
    event_id: str
    event_type: str
    timestamp: str
    step_id: int | None
    tool_call_id: str | None
    model_request_id: str | None
    status: str | None
    duration_ms: int | None
    error_code: str | None
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "timestamp": self.timestamp,
            "step_id": self.step_id,
            "tool_call_id": self.tool_call_id,
            "model_request_id": self.model_request_id,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "error_code": self.error_code,
            "attributes": self.attributes,
        }


@dataclass(frozen=True, slots=True)
class ToolCallView:
    call_id: str
    run_id: str
    tool_name: str
    args_digest: str
    state: str
    attempts: int
    created_at: str
    updated_at: str
    result_status: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "run_id": self.run_id,
            "tool_name": self.tool_name,
            "args_digest": self.args_digest,
            "state": self.state,
            "attempts": self.attempts,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "result_status": self.result_status,
        }


@dataclass(frozen=True, slots=True)
class ApprovalView:
    approval_id: str
    run_id: str
    tool_call_id: str
    args_digest: str
    scope: str
    granted_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "run_id": self.run_id,
            "tool_call_id": self.tool_call_id,
            "args_digest": self.args_digest,
            "scope": self.scope,
            "granted_at": self.granted_at,
        }


@dataclass(frozen=True, slots=True)
class RunDetail:
    summary: RunSummary
    events: tuple[EventView, ...]
    tool_calls: tuple[ToolCallView, ...]
    approvals: tuple[ApprovalView, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary": self.summary.to_dict(),
            "events": [event.to_dict() for event in self.events],
            "tool_calls": [call.to_dict() for call in self.tool_calls],
            "approvals": [approval.to_dict() for approval in self.approvals],
        }


class RunViewer:
    """只读查询 SQLite 中的运行记录。"""

    def __init__(self, database: SqliteDatabase | str | Path) -> None:
        self._database = (
            database if isinstance(database, SqliteDatabase) else SqliteDatabase(database)
        )

    @property
    def database(self) -> SqliteDatabase:
        return self._database

    async def list_runs(self, *, limit: int = 20) -> tuple[RunSummary, ...]:
        return await asyncio.to_thread(self._list_runs_sync, limit)

    def _list_runs_sync(self, limit: int) -> tuple[RunSummary, ...]:
        if limit < 1:
            raise ValueError("limit 必须大于 0")
        if not self._database.path.is_file():
            return ()
        connection = self._database.connect()
        try:
            if not _has_tables(connection):
                return ()
            rows = connection.execute(
                f"SELECT {_SUMMARY_COLUMNS} FROM conversation c "
                "JOIN run_state r ON r.run_id = c.current_run_id "
                "ORDER BY r.updated_at DESC, c.conversation_id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return tuple(_summary_from_row(row) for row in rows)
        except sqlite3.OperationalError:
            # 尚未初始化的空库/缺表：当作没有记录，不修改数据库。
            return ()
        finally:
            connection.close()

    async def get_run(self, identifier: str) -> RunDetail:
        return await asyncio.to_thread(self._get_run_sync, identifier)

    def _get_run_sync(self, identifier: str) -> RunDetail:
        if not self._database.path.is_file():
            raise PersistenceError(f"没有持久化数据（{self._database.path}）")
        connection = self._database.connect()
        try:
            if not _has_tables(connection):
                raise PersistenceError("持久化数据库尚未初始化")
            base = (
                f"SELECT {_SUMMARY_COLUMNS} FROM conversation c "
                "JOIN run_state r ON r.run_id = c.current_run_id "
            )
            row = connection.execute(base + "WHERE c.conversation_id = ?", (identifier,)).fetchone()
            if row is None:
                row = connection.execute(base + "WHERE r.run_id = ?", (identifier,)).fetchone()
            if row is None:
                raise PersistenceError(f"找不到 run 或 conversation: {identifier!r}")
            summary = _summary_from_row(row)
            events = tuple(
                _event_from_row(event)
                for event in connection.execute(
                    "SELECT * FROM event WHERE run_id = ? OR "
                    "(run_id IS NULL AND conversation_id = ?) ORDER BY seq",
                    (summary.run_id, summary.conversation_id),
                ).fetchall()
            )
            tool_calls = tuple(
                _tool_call_from_row(call)
                for call in connection.execute(
                    "SELECT * FROM tool_call WHERE run_id = ? ORDER BY created_at, call_id",
                    (summary.run_id,),
                ).fetchall()
            )
            approvals = tuple(
                ApprovalView(
                    approval_id=str(row2["approval_id"]),
                    run_id=str(row2["run_id"]),
                    tool_call_id=str(row2["tool_call_id"]),
                    args_digest=str(row2["args_digest"]),
                    scope=str(row2["scope"]),
                    granted_at=str(row2["granted_at"]),
                )
                for row2 in connection.execute(
                    "SELECT * FROM approval WHERE run_id = ? ORDER BY granted_at, approval_id",
                    (summary.run_id,),
                ).fetchall()
            )
            return RunDetail(
                summary=summary,
                events=events,
                tool_calls=tool_calls,
                approvals=approvals,
            )
        except sqlite3.OperationalError as exc:
            raise PersistenceError(f"读取运行记录失败: {exc}") from exc
        finally:
            connection.close()


def render_summary(summary: RunSummary) -> str:
    extras = [
        f"conversation={summary.conversation_id}",
        f"status={summary.status}",
        f"step={summary.step}",
        f"updated={summary.updated_at}",
    ]
    if summary.last_event:
        extras.append(f"last_event={summary.last_event}")
    if summary.pending_approval:
        extras.append(f"pending_approval={summary.pending_approval}")
    extras.extend(
        [
            f"events={summary.event_count}",
            f"tool_calls={summary.tool_call_count}",
            f"approvals={summary.approval_count}",
        ]
    )
    return f"{summary.run_id}  " + "  ".join(extras)


def render_detail(detail: RunDetail) -> str:
    summary = detail.summary
    lines = [render_summary(summary)]
    if detail.events:
        lines.append("时间线:")
        for event in detail.events:
            parts = [f"  {event.timestamp}", event.event_type]
            if event.step_id is not None:
                parts.append(f"step={event.step_id}")
            if event.tool_call_id:
                parts.append(f"tool_call={event.tool_call_id}")
            if event.model_request_id:
                parts.append(f"request={event.model_request_id}")
            if event.status:
                parts.append(f"status={event.status}")
            if event.duration_ms is not None:
                parts.append(f"duration_ms={event.duration_ms}")
            if event.error_code:
                parts.append(f"error={event.error_code}")
            if event.attributes:
                parts.append(
                    "attributes=" + json.dumps(event.attributes, ensure_ascii=False, sort_keys=True)
                )
            lines.append(" ".join(parts))
    else:
        lines.append("时间线: （无事件）")
    if detail.tool_calls:
        lines.append("工具调用:")
        for call in detail.tool_calls:
            result = call.result_status or "—"
            lines.append(
                f"  {call.call_id} tool={call.tool_name} state={call.state} "
                f"attempts={call.attempts} result={result}"
            )
    if detail.approvals:
        lines.append("审批:")
        for approval in detail.approvals:
            lines.append(
                f"  {approval.approval_id} tool_call={approval.tool_call_id} "
                f"scope={approval.scope} granted_at={approval.granted_at}"
            )
    return "\n".join(lines)


def _has_tables(connection: sqlite3.Connection) -> bool:
    required = {"conversation", "run_state", "event", "tool_call", "approval"}
    rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    names = {str(row[0]) for row in rows}
    return required <= names


def _summary_from_row(row: sqlite3.Row) -> RunSummary:
    return RunSummary(
        run_id=str(row["run_id"]),
        conversation_id=str(row["conversation_id"]),
        status=str(row["status"]),
        step=int(row["step"]),
        updated_at=str(row["updated_at"]),
        pending_approval=row["pending_approval"],
        event_count=int(row["event_count"]),
        tool_call_count=int(row["tool_call_count"]),
        approval_count=int(row["approval_count"]),
        last_event=row["last_event"],
    )


def _event_from_row(row: sqlite3.Row) -> EventView:
    attributes = _json_object(row["attributes_json"])
    return EventView(
        event_id=str(row["event_id"]),
        event_type=str(row["event_type"]),
        timestamp=str(row["timestamp"]),
        step_id=row["step_id"],
        tool_call_id=row["tool_call_id"],
        model_request_id=row["model_request_id"],
        status=row["status"],
        duration_ms=row["duration_ms"],
        error_code=row["error_code"],
        attributes=attributes,
    )


def _tool_call_from_row(row: sqlite3.Row) -> ToolCallView:
    return ToolCallView(
        call_id=str(row["call_id"]),
        run_id=str(row["run_id"]),
        tool_name=str(row["tool_name"]),
        args_digest=str(row["args_digest"]),
        state=str(row["state"]),
        attempts=int(row["attempts"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        result_status=_result_status(row["result_json"]),
    )


def _result_status(raw: object) -> str | None:
    if raw is None:
        return None
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return None
    if isinstance(parsed, Mapping):
        status = parsed.get("status")
        return str(status) if isinstance(status, str) else None
    return None


def _json_object(raw: object) -> dict[str, Any]:
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError) as exc:
        raise PersistenceError("事件 attributes_json 不是合法 JSON") from exc
    if not isinstance(parsed, dict):
        raise PersistenceError("事件 attributes_json 必须是 JSON object")
    return {str(key): value for key, value in parsed.items()}
