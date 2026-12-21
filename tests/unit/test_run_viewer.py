"""M4-T7：只读 RunViewer（runs list/show 的数据层）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from reliable_agent.application.run_viewer import (
    RunViewer,
    render_detail,
    render_summary,
)
from reliable_agent.domain.approval import Approval
from reliable_agent.domain.context import ToolCallRecord
from reliable_agent.domain.errors import PersistenceError
from reliable_agent.domain.events import EventType, RuntimeEvent
from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.domain.state import ConversationState, ToolCallState
from reliable_agent.domain.tools import ToolResult
from reliable_agent.infrastructure.persistence import SqlitePersistence

CONV = "conv_view"
RUN = "run_view"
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


async def _seed(tmp_path: Path) -> SqlitePersistence:
    persistence = SqlitePersistence(tmp_path / "state.db")
    await persistence.initialize()
    await persistence.acquire_lease(CONV, HOLDER, ttl_seconds=300)
    state = ConversationState(conversation_id=CONV, run_id=RUN)
    state.start()
    state.begin_step()
    state.complete("OK")
    events = [
        _event("e1", EventType.RUN_STARTED, status="running"),
        _event("e2", EventType.MODEL_REQUESTED, step=1, request_id="req_1"),
        _event(
            "e3",
            EventType.MODEL_RESPONDED,
            step=1,
            request_id="req_1",
            duration_ms=12,
            status="ok",
        ),
        _event(
            "e4",
            EventType.TOOL_PROPOSED,
            step=1,
            tool_call_id="call_1",
            attributes={"tool": "read_file"},
        ),
        _event(
            "e5",
            EventType.CONTEXT_COMPACTED,
            step=1,
            attributes={"strategy": "trim_tool_outputs", "after_tokens": 100},
        ),
        _event(
            "e6",
            EventType.RUN_COMPLETED,
            status="final_answer",
            attributes={"termination": "final_answer"},
        ),
    ]
    state.version = await persistence.commit(state, 0, events, holder=HOLDER)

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
            approval_id="appr_view",
            run_id=RUN,
            tool_call_id="call_1",
            args_digest="a" * 64,
            scope="once",
            granted_at=now,
        ),
        holder=HOLDER,
    )
    return persistence


async def test_list_runs_summary_and_missing_db(tmp_path: Path) -> None:
    assert await RunViewer(tmp_path / "missing.db").list_runs() == ()
    viewer = RunViewer(tmp_path / "empty.db")
    # 未初始化 schema 的空库也不应崩溃/创建记录
    assert await viewer.list_runs() == ()

    persistence = await _seed(tmp_path)
    summaries = await RunViewer(persistence.database).list_runs()

    assert len(summaries) == 1
    summary = summaries[0]
    assert summary.run_id == RUN
    assert summary.conversation_id == CONV
    assert summary.status == "COMPLETED"
    assert summary.step == 1
    assert summary.pending_approval is None
    assert summary.event_count == 6
    assert summary.tool_call_count == 1
    assert summary.approval_count == 1
    assert summary.last_event == "run.completed"
    assert summary.to_dict()["event_count"] == 6
    rendered = render_summary(summary)
    assert (
        RUN in rendered
        and "status=COMPLETED" in rendered
        and "last_event=run.completed" in rendered
    )


async def test_get_run_by_conversation_or_run_id_and_detail(tmp_path: Path) -> None:
    persistence = await _seed(tmp_path)
    viewer = RunViewer(persistence.database)

    by_conversation = await viewer.get_run(CONV)
    by_run = await viewer.get_run(RUN)

    assert by_conversation == by_run
    detail = by_conversation
    assert detail.summary.run_id == RUN
    assert [event.event_type for event in detail.events] == [
        "run.started",
        "model.requested",
        "model.responded",
        "tool.proposed",
        "context.compacted",
        "run.completed",
    ]
    responded = detail.events[2]
    assert responded.duration_ms == 12
    assert responded.model_request_id == "req_1"
    assert detail.events[4].attributes["strategy"] == "trim_tool_outputs"
    assert detail.events[-1].attributes["termination"] == "final_answer"
    call = detail.tool_calls[0]
    assert call.tool_name == "read_file"
    assert call.state == "SUCCEEDED"
    assert call.result_status == "success"
    assert detail.approvals[0].approval_id == "appr_view"
    assert detail.approvals[0].tool_call_id == "call_1"

    payload = detail.to_dict()
    text = json.dumps(payload, ensure_ascii=False)
    assert "model.requested" in text and "appr_view" in text
    rendered = render_detail(detail)
    assert "model.requested" in rendered
    assert "duration_ms=12" in rendered
    assert "tool=read_file" in rendered
    assert "appr_view" in rendered
    assert "trim_tool_outputs" in rendered


async def test_get_run_unknown_and_read_only(tmp_path: Path) -> None:
    persistence = await _seed(tmp_path)
    viewer = RunViewer(persistence.database)

    with pytest.raises(PersistenceError, match="找不到"):
        await viewer.get_run("run_missing")

    before = await persistence.load(CONV)
    assert before is not None
    await viewer.get_run(RUN)
    await viewer.list_runs()
    after = await persistence.load(CONV)
    assert after is not None
    assert after.version == before.version
    assert after.status is before.status
    assert after.messages == before.messages
    # viewer 之后 lease 仍属于种子 holder，没有被改动
    assert await persistence.lease_holder(CONV) == HOLDER


async def test_empty_initialized_database_list_is_empty(tmp_path: Path) -> None:
    persistence = SqlitePersistence(tmp_path / "state.db")
    await persistence.initialize()
    viewer = RunViewer(persistence.database)

    assert await viewer.list_runs() == ()
    with pytest.raises(PersistenceError):
        await viewer.get_run("nope")
