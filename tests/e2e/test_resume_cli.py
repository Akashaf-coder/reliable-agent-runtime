"""M4-T6：`rar ask --persist` 与 `rar resume` 的 CLI 行为。"""

from __future__ import annotations

import asyncio
import importlib
import sqlite3
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from reliable_agent.application.event_sinks import InMemoryEventSink
from reliable_agent.application.services import AgentService
from reliable_agent.config import Settings
from reliable_agent.domain.context import ToolCallRecord
from reliable_agent.domain.digest import stable_digest
from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.domain.messages import Message
from reliable_agent.domain.state import ConversationState, ToolCallState
from reliable_agent.infrastructure.persistence import SqlitePersistence
from reliable_agent.infrastructure.providers.fake import FakeProvider, text_step
from reliable_agent.interfaces import cli

runner = CliRunner()


def _inject(provider: FakeProvider) -> None:
    def factory(
        settings: Settings,
        workspace: Path,
        events: InMemoryEventSink,
        approver: Any = None,
    ) -> AgentService:
        return AgentService(
            settings=settings,
            workspace=workspace,
            provider=provider,
            events=events,
            approver=approver,
        )

    cli._service = factory


def _restore() -> None:
    importlib.reload(cli)


def _message(role: str, content: str, *, message_id: str, **kwargs: Any) -> Message:
    return Message(
        id=message_id,
        role=role,  # type: ignore[arg-type]
        content=content,
        created_at=to_iso(utc_now()),
        **kwargs,
    )


async def _seed_state(
    workspace: Path,
    conversation_id: str,
    *,
    pending_call_id: str | None = None,
    side_effect_tool: str | None = None,
    side_effect_args: dict[str, Any] | None = None,
) -> None:
    path = workspace / ".runtime" / "state.db"
    persistence = SqlitePersistence(path, pid_alive=lambda pid: False)
    await persistence.initialize()
    state = ConversationState(conversation_id=conversation_id, run_id="run_cli")
    state.start()
    state.begin_step()
    state.append_message(_message("user", "问题", message_id="msg_u"))
    if pending_call_id is not None:
        state.append_message(
            _message(
                "assistant",
                "",
                message_id="msg_a",
                metadata={
                    "tool_calls": [
                        {
                            "id": pending_call_id,
                            "name": side_effect_tool or "read_file",
                            "arguments": side_effect_args or {"path": "a"},
                        }
                    ]
                },
            )
        )
    holder = "crashed:999999:dead"
    await persistence.acquire_lease(conversation_id, holder, ttl_seconds=300)
    state.version = await persistence.commit(state, 0, [], holder=holder)
    if pending_call_id is not None and side_effect_tool is not None:
        args = side_effect_args or {"path": "a"}
        now = to_iso(utc_now())
        record = ToolCallRecord(
            call_id=pending_call_id,
            run_id="run_cli",
            tool_name=side_effect_tool,
            args_digest=stable_digest(dict(args)),
            state=ToolCallState.CLAIMED,
            created_at=now,
            updated_at=now,
        )
        await persistence.claim_tool_call(record, holder=holder)


def _conversation_status(path: Path, conversation_id: str) -> str:
    connection = sqlite3.connect(path)
    try:
        row = connection.execute(
            "SELECT status FROM run_state WHERE conversation_id = ?", (conversation_id,)
        ).fetchone()
        assert row is not None
        return str(row[0])
    finally:
        connection.close()


def test_ask_with_persist_writes_sqlite_state(tmp_path: Path) -> None:
    _inject(FakeProvider([text_step("persisted answer")]))
    try:
        result = runner.invoke(cli.app, ["ask", "保存这个问题", "-w", str(tmp_path), "--persist"])
    finally:
        _restore()

    assert result.exit_code == 0, result.output
    assert "persisted answer" in result.output
    assert "会话: conv_" in result.output
    path = tmp_path / ".runtime" / "state.db"
    assert path.is_file()
    connection = sqlite3.connect(path)
    try:
        rows = connection.execute(
            "SELECT conversation_id, current_run_id FROM conversation"
        ).fetchall()
        assert len(rows) == 1
        conversation_id = str(rows[0][0])
        assert _conversation_status(path, conversation_id) == "COMPLETED"
    finally:
        connection.close()


def test_resume_command_continues_running_conversation(tmp_path: Path) -> None:
    asyncio.run(_seed_state(tmp_path, "conv_cli"))
    _inject(FakeProvider([text_step("resumed via cli")]))
    try:
        result = runner.invoke(cli.app, ["resume", "conv_cli", "-w", str(tmp_path)])
    finally:
        _restore()

    assert result.exit_code == 0, result.output
    assert "resumed via cli" in result.output
    assert "终止原因: final_answer" in result.output
    assert "会话: conv_cli" in result.output
    assert _conversation_status(tmp_path / ".runtime" / "state.db", "conv_cli") == "COMPLETED"


def test_resume_command_manual_exit_code_for_unknown_side_effect(tmp_path: Path) -> None:
    asyncio.run(
        _seed_state(
            tmp_path,
            "conv_manual",
            pending_call_id="call_unknown",
            side_effect_tool="run_command",
            side_effect_args={"argv": ["ls"]},
        )
    )
    provider = FakeProvider([text_step("must not be called")])
    _inject(provider)
    try:
        result = runner.invoke(cli.app, ["resume", "conv_manual", "-w", str(tmp_path)])
    finally:
        _restore()

    assert result.exit_code == 2, result.output
    assert "需要人工处理" in result.output
    assert "unknown_outcome_calls: call_unknown" in result.output
    assert "must not be called" not in result.output
    assert provider.requests == ()
    assert _conversation_status(tmp_path / ".runtime" / "state.db", "conv_manual") == (
        "WAITING_APPROVAL"
    )


def test_resume_command_unknown_conversation_fails(tmp_path: Path) -> None:
    _inject(FakeProvider([]))
    try:
        result = runner.invoke(cli.app, ["resume", "conv_missing", "-w", str(tmp_path)])
    finally:
        _restore()

    assert result.exit_code == 2, result.output
    assert "恢复失败" in result.output
