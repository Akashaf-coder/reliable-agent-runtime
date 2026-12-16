"""确定性结构化摘要器（M3-T5，ADR-0007 §5）。"""

from __future__ import annotations

from typing import Any

import pytest

from reliable_agent.application.summarizer import (
    MAX_ITEMS,
    DeterministicSummarizer,
    render_summary,
)
from reliable_agent.domain.context_engine import Summarizer, SummaryFields
from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.domain.messages import Message
from reliable_agent.domain.state import RunStatus
from tests.factories import make_state

SUMMARIZER = DeterministicSummarizer()


def _msg(
    role: str,
    content: str,
    *,
    message_id: str | None = None,
    tool_call_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> Message:
    return Message(
        id=message_id or f"m_{role}_{abs(hash(content))}",
        role=role,  # type: ignore[arg-type]
        content=content,
        created_at=to_iso(utc_now()),
        tool_call_id=tool_call_id,
        metadata=metadata or {},
    )


def _assistant_calls(*calls: dict[str, Any]) -> Message:
    return _msg("assistant", "", metadata={"tool_calls": list(calls)})


# ---- SummaryFields --------------------------------------------------------


def test_summary_fields_normalize_lists_to_tuples() -> None:
    fields = SummaryFields(goal="g", completed=["a", "b"])  # type: ignore[arg-type]

    assert fields.completed == ("a", "b")
    assert fields.is_empty() is False


def test_empty_summary_fields() -> None:
    assert SummaryFields().is_empty() is True


def test_summary_fields_reject_single_string_for_list_field() -> None:
    with pytest.raises(DomainValidationError, match="completed"):
        SummaryFields(completed="not-a-list")  # type: ignore[arg-type]


def test_summary_fields_reject_non_string_items() -> None:
    with pytest.raises(DomainValidationError):
        SummaryFields(completed=[1, 2])  # type: ignore[arg-type]


def test_summarizer_satisfies_protocol() -> None:
    assert isinstance(SUMMARIZER, Summarizer)
    assert SUMMARIZER.version == "structured-v1"


# ---- DeterministicSummarizer ---------------------------------------------


async def test_extracts_goal_from_last_user_message() -> None:
    state = make_state()
    messages = [
        _msg("user", "旧目标"),
        _msg("assistant", "旧答复"),
        _msg("user", "当前目标：修复登录"),
    ]

    fields = await SUMMARIZER.summarize(state, messages)

    assert fields.goal == "当前目标：修复登录"


async def test_goal_falls_back_to_fact_then_empty() -> None:
    state = make_state(RunStatus.RUNNING)
    state.record_fact("goal", "来自 facts 的目标")

    from_fact = await SUMMARIZER.summarize(state, [_msg("assistant", "没有 user 消息")])
    empty = await SUMMARIZER.summarize(make_state(), [_msg("assistant", "没有目标")])

    assert from_fact.goal == "来自 facts 的目标"
    assert empty.goal == ""


async def test_completed_taken_from_assistant_messages_only() -> None:
    state = make_state()
    messages = [
        _msg("user", "目标"),
        _msg("assistant", "已完成 A"),
        _msg("assistant", "已完成 B"),
        _msg("tool", '{"status": "success"}', tool_call_id="c1"),
    ]

    fields = await SUMMARIZER.summarize(state, messages)

    assert fields.completed == ("已完成 A", "已完成 B")


async def test_compaction_summary_is_not_summarized_into_completed() -> None:
    state = make_state()
    messages = [
        _msg(
            "system",
            "[会话摘要]",
            metadata={"kind": "compaction_summary"},
        )
    ]

    fields = await SUMMARIZER.summarize(state, messages)

    assert fields.completed == ()


async def test_failed_attempts_from_error_tool_results() -> None:
    state = make_state()
    messages = [
        _msg(
            "tool",
            '{"status":"error","error":{"code":"execution_failed","message":"磁盘错误"}}',
            tool_call_id="c1",
        ),
        _msg(
            "tool",
            '{"status":"denied","error":{"code":"permission_denied","message":"人工拒绝"}}',
            tool_call_id="c2",
        ),
        _msg("tool", '{"status":"success"}', tool_call_id="c3"),
    ]

    fields = await SUMMARIZER.summarize(state, messages)

    assert fields.failed_attempts == (
        "execution_failed: 磁盘错误",
        "permission_denied: 人工拒绝",
    )


async def test_failed_attempt_uses_metadata_status_when_content_not_json() -> None:
    state = make_state()
    messages = [
        _msg("tool", "[工具输出已裁剪…]", tool_call_id="c1", metadata={"status": "timeout"}),
    ]

    fields = await SUMMARIZER.summarize(state, messages)

    assert fields.failed_attempts == ("timeout",)


async def test_pending_calls_include_unresolved_and_pending_approval() -> None:
    state = make_state(RunStatus.RUNNING)
    state.wait_for_approval("appr_9")
    messages = [
        _assistant_calls(
            {"id": "c1", "name": "read_file", "arguments": {}},
            {"id": "c2", "name": "write_file", "arguments": {}},
        ),
        _msg("tool", '{"status": "success"}', tool_call_id="c1"),
    ]

    fields = await SUMMARIZER.summarize(state, messages)

    assert fields.pending_calls == ("write_file:c2", "approval:appr_9")


async def test_files_changed_from_facts_and_write_tool_arguments() -> None:
    state = make_state(RunStatus.RUNNING)
    state.record_fact("files_changed", ["a.py"])
    messages = [
        _assistant_calls({"id": "c1", "name": "write_file", "arguments": {"path": "b.py"}}),
        _assistant_calls({"id": "c2", "name": "read_file", "arguments": {"path": "c.py"}}),
    ]

    fields = await SUMMARIZER.summarize(state, messages)

    assert fields.files_changed == ("a.py", "b.py")


async def test_decisions_open_issues_next_step_from_facts() -> None:
    state = make_state(RunStatus.RUNNING)
    state.record_fact("decisions", ["用 SQLite"])
    state.record_fact("open_issues", ["迁移未测"])
    state.record_fact("next_step", "写迁移测试")

    fields = await SUMMARIZER.summarize(state, [])

    assert fields.decisions == ("用 SQLite",)
    assert fields.open_issues == ("迁移未测",)
    assert fields.next_step == "写迁移测试"
    assert fields.completed == ()  # 没有信息就留空，不编造


async def test_ignores_state_messages_outside_the_provided_range() -> None:
    """摘要只针对传入的旧消息，不偷偷读取 state 里的其他内容。"""
    state = make_state(RunStatus.RUNNING)
    from tests.factories import make_message

    state.append_message(make_message(content="目标", role="user"))
    state.append_message(make_message(content="不应该被摘要的答复", role="assistant"))

    fields = await SUMMARIZER.summarize(state, [_msg("assistant", "范围内答复")])

    assert fields.completed == ("范围内答复",)
    assert fields.goal == ""


async def test_item_limits() -> None:
    state = make_state()
    messages = [_msg("assistant", f"答复 {i}") for i in range(MAX_ITEMS + 5)]

    fields = await SUMMARIZER.summarize(state, messages)

    assert len(fields.completed) == MAX_ITEMS
    assert fields.completed[-1] == f"答复 {MAX_ITEMS + 4}"


# ---- render ---------------------------------------------------------------


def test_render_summary_contains_all_sections_and_version() -> None:
    fields = SummaryFields(
        goal="修复登录",
        completed=("读取代码",),
        files_changed=("app.py",),
        decisions=("保留旧接口",),
        open_issues=("未跑测试",),
        failed_attempts=("execution_failed: 磁盘错误",),
        next_step="运行测试",
        pending_calls=("write_file:c2",),
    )

    rendered = render_summary(fields, "structured-v1")

    assert "structured-v1" in rendered
    assert "修复登录" in rendered
    assert "读取代码" in rendered
    assert "app.py" in rendered
    assert "保留旧接口" in rendered
    assert "未跑测试" in rendered
    assert "execution_failed: 磁盘错误" in rendered
    assert "运行测试" in rendered
    assert "write_file:c2" in rendered


def test_render_summary_marks_empty_sections() -> None:
    rendered = render_summary(SummaryFields(), "structured-v1")

    assert "目标: （无）" in rendered
    assert "已完成: （无）" in rendered
    assert "待处理调用/审批: （无）" in rendered
