"""M4-T7：`rar runs list/show` 只读查看与 --json。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

from typer.testing import CliRunner

from reliable_agent.domain.approval import Approval
from reliable_agent.domain.context import ToolCallRecord
from reliable_agent.domain.events import EventType, RuntimeEvent
from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.domain.state import ConversationState, ToolCallState
from reliable_agent.domain.tools import ToolResult
from reliable_agent.infrastructure.persistence import SqlitePersistence
from reliable_agent.interfaces import cli

runner = CliRunner()
CONV = "conv_runs_cli"
RUN = "run_runs_cli"
HOLDER = "holder:999999:dead"


def _event(
    event_id: str,
    event_type: EventType,
    *,
    step: int | None = None,
    request_id: str | None = None,
    tool_call_id: str | None = None,
    duration_ms: int | None = None,
    status: str | None = None,
    attributes: dict[str, object] | None = None,
) -> RuntimeEvent:
    return RuntimeEvent(
        event_id=event_id,
        event_type=event_type,
        timestamp=to_iso(utc_now()),
        conversation_id=CONV,
        run_id=RUN,
        step_id=step,
        model_request_id=request_id,
        tool_call_id=tool_call_id,
        duration_ms=duration_ms,
        status=status,
        attributes=attributes or {},
    )


async def _seed(workspace: Path, *, secret: bool = False) -> None:
    path = workspace / ".runtime" / "state.db"
    persistence = SqlitePersistence(path)
    await persistence.initialize()
    await persistence.acquire_lease(CONV, HOLDER, ttl_seconds=300)
    state = ConversationState(conversation_id=CONV, run_id=RUN)
    state.start()
    state.begin_step()
    state.complete("完成")
    extra: dict[str, object] = (
        {"api_key": "sk-1234567890", "note": "password=hunter2"} if secret else {}
    )
    events = [
        _event("e1", EventType.RUN_STARTED, status="running"),
        _event("e2", EventType.MODEL_REQUESTED, step=1, request_id="req_1"),
        _event(
            "e3", EventType.MODEL_RESPONDED, step=1, request_id="req_1", duration_ms=12, status="ok"
        ),
        _event(
            "e4",
            EventType.CONTEXT_COMPACTED,
            step=1,
            attributes={"strategy": "trim_tool_outputs", "after_tokens": 100, **extra},
        ),
        _event(
            "e5",
            EventType.TOOL_PROPOSED,
            step=1,
            tool_call_id="call_1",
            attributes={"tool": "read_file"},
        ),
        _event(
            "e6",
            EventType.RUN_COMPLETED,
            status="final_answer",
            attributes={"termination": "final_answer"},
        ),
    ]
    await persistence.commit(state, 0, events, holder=HOLDER)
    now = to_iso(utc_now())
    record = ToolCallRecord(
        call_id="call_1",
        run_id=RUN,
        tool_name="read_file",
        args_digest="a" * 64,
        state=ToolCallState.CLAIMED,
        created_at=now,
        updated_at=now,
    )
    await persistence.claim_tool_call(record, holder=HOLDER)
    await persistence.complete_tool_call(
        "call_1", ToolResult.success("call_1", output="ok"), holder=HOLDER
    )
    await persistence.record_approval(
        Approval(
            approval_id="appr_cli",
            run_id=RUN,
            tool_call_id="call_1",
            args_digest="a" * 64,
            scope="once",
            granted_at=now,
        ),
        holder=HOLDER,
    )


def test_runs_list_text_and_json(tmp_path: Path) -> None:
    asyncio.run(_seed(tmp_path))

    text = runner.invoke(cli.app, ["runs", "list", "-w", str(tmp_path)])
    assert text.exit_code == 0, text.output
    assert RUN in text.output
    assert "status=COMPLETED" in text.output
    assert "last_event=run.completed" in text.output

    as_json = runner.invoke(cli.app, ["runs", "list", "-w", str(tmp_path), "--json"])
    assert as_json.exit_code == 0, as_json.output
    payload = json.loads(as_json.output)
    assert [run["run_id"] for run in payload["runs"]] == [RUN]
    assert payload["runs"][0]["conversation_id"] == CONV
    assert payload["runs"][0]["event_count"] == 6
    assert payload["runs"][0]["tool_call_count"] == 1
    assert payload["runs"][0]["approval_count"] == 1


def test_runs_show_by_run_and_conversation(tmp_path: Path) -> None:
    asyncio.run(_seed(tmp_path))

    by_run = runner.invoke(cli.app, ["runs", "show", RUN, "-w", str(tmp_path)])
    by_conv = runner.invoke(cli.app, ["runs", "show", CONV, "-w", str(tmp_path)])
    assert by_run.exit_code == 0, by_run.output
    assert by_conv.exit_code == 0, by_conv.output
    assert "model.requested" in by_run.output
    assert "duration_ms=12" in by_run.output
    assert "tool=read_file" in by_run.output
    assert "state=SUCCEEDED" in by_run.output
    assert "appr_cli" in by_run.output
    assert "trim_tool_outputs" in by_run.output
    assert "run.completed" in by_run.output

    as_json = runner.invoke(cli.app, ["runs", "show", RUN, "-w", str(tmp_path), "--json"])
    assert as_json.exit_code == 0, as_json.output
    payload = json.loads(as_json.output)
    assert payload["summary"]["run_id"] == RUN
    assert [event["event_type"] for event in payload["events"]] == [
        "run.started",
        "model.requested",
        "model.responded",
        "context.compacted",
        "tool.proposed",
        "run.completed",
    ]
    assert payload["tool_calls"][0]["state"] == "SUCCEEDED"
    assert payload["approvals"][0]["approval_id"] == "appr_cli"


def test_runs_list_empty_and_show_missing(tmp_path: Path) -> None:
    empty = runner.invoke(cli.app, ["runs", "list", "-w", str(tmp_path)])
    assert empty.exit_code == 0, empty.output
    assert "没有运行记录" in empty.output
    as_json = runner.invoke(cli.app, ["runs", "list", "-w", str(tmp_path), "--json"])
    assert json.loads(as_json.output) == {"runs": []}

    missing = runner.invoke(cli.app, ["runs", "show", "run_missing", "-w", str(tmp_path)])
    assert missing.exit_code == 2
    assert "读取运行记录失败" in missing.output


def test_runs_view_never_exposes_secret_attributes(tmp_path: Path) -> None:
    asyncio.run(_seed(tmp_path, secret=True))

    text = runner.invoke(cli.app, ["runs", "show", RUN, "-w", str(tmp_path)])
    as_json = runner.invoke(cli.app, ["runs", "show", RUN, "-w", str(tmp_path), "--json"])
    assert text.exit_code == 0 and as_json.exit_code == 0
    assert "sk-1234567890" not in text.output
    assert "sk-1234567890" not in as_json.output
    assert "hunter2" not in text.output
    assert "hunter2" not in as_json.output
    assert "[REDACTED]" in text.output
    assert "[REDACTED]" in as_json.output
    payload = json.loads(as_json.output)
    compacted = next(e for e in payload["events"] if e["event_type"] == "context.compacted")
    assert compacted["attributes"]["api_key"] == "[REDACTED]"
    assert compacted["attributes"]["note"] == "[REDACTED]"
    assert compacted["attributes"]["strategy"] == "trim_tool_outputs"


def test_viewer_does_not_modify_database(tmp_path: Path) -> None:
    asyncio.run(_seed(tmp_path))
    path = tmp_path / ".runtime" / "state.db"
    connection = sqlite3.connect(path)
    before = connection.execute(
        "SELECT status, version FROM run_state WHERE run_id = ?", (RUN,)
    ).fetchone()
    connection.close()

    runner.invoke(cli.app, ["runs", "list", "-w", str(tmp_path)])
    runner.invoke(cli.app, ["runs", "show", RUN, "-w", str(tmp_path), "--json"])

    connection = sqlite3.connect(path)
    after = connection.execute(
        "SELECT status, version FROM run_state WHERE run_id = ?", (RUN,)
    ).fetchone()
    connection.close()
    assert before == after == ("COMPLETED", 1)
