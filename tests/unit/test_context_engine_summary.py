"""上下文引擎的结构化摘要、锚点与保守降级（M3-T5）。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from reliable_agent.application.context_engine import DefaultContextEngine
from reliable_agent.application.token_estimator import HeuristicTokenEstimator
from reliable_agent.domain.context_engine import (
    ContextBudget,
    PreparedContext,
    Summarizer,
    SummaryFields,
)
from reliable_agent.domain.errors import ContextBudgetExceeded
from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.domain.messages import Message
from reliable_agent.domain.state import ConversationState, RunStatus
from tests.factories import make_message, make_state


class _SpySummarizer:
    version = "spy-v1"

    def __init__(
        self,
        fields: SummaryFields | None = None,
        *,
        error: Exception | None = None,
        raw: Any = None,
    ) -> None:
        self.calls: list[list[Message]] = []
        self._fields = fields or SummaryFields(
            goal="汇总目标", completed=("已完成 A",), next_step="继续"
        )
        self._error = error
        self._raw = raw

    async def summarize(
        self, state: ConversationState, messages: Sequence[Message]
    ) -> SummaryFields:
        self.calls.append(list(messages))
        if self._error is not None:
            raise self._error
        if self._raw is not None:
            return self._raw  # type: ignore[no-any-return]
        return self._fields


class _RaisingSummarizer:
    version = "broken-v1"

    async def summarize(
        self, state: ConversationState, messages: Sequence[Message]
    ) -> SummaryFields:
        raise RuntimeError("summary backend down")


def _budget(available: int) -> ContextBudget:
    return ContextBudget(
        max_input_tokens=available, reserved_output_tokens=0, safety_margin_tokens=0
    )


def _engine(
    summarizer: Summarizer | None,
    *,
    keep_recent: int = 3,
) -> DefaultContextEngine:
    return DefaultContextEngine(
        estimator=HeuristicTokenEstimator(),
        summarizer=summarizer,
        keep_recent_messages=keep_recent,
        max_tool_output_tokens=100_000,
        preview_chars=50,
    )


def _msg(
    role: str,
    content: str,
    *,
    message_id: str,
    tool_call_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> Message:
    return Message(
        id=message_id,
        role=role,  # type: ignore[arg-type]
        content=content,
        created_at=to_iso(utc_now()),
        tool_call_id=tool_call_id,
        metadata=metadata or {},
    )


def _long_state() -> ConversationState:
    state = make_state(RunStatus.CREATED)
    for index in range(12):
        state.append_message(_msg("user", f"问题{index} " + "x" * 200, message_id=f"u{index}"))
        state.append_message(_msg("assistant", f"答复{index} " + "y" * 200, message_id=f"a{index}"))
    state.append_message(_msg("user", "最终目标", message_id="final_user"))
    return state


# ---- 摘要生效 -------------------------------------------------------------


async def test_fits_without_summary_when_under_budget() -> None:
    spy = _SpySummarizer()
    state = make_state(RunStatus.CREATED)
    state.append_message(make_message(content="短问题"))

    prepared = await _engine(spy).prepare(state, _budget(100_000))

    assert prepared.compaction_applied is False
    assert prepared.manifest["strategy"] == "none"
    assert prepared.manifest["degraded"] is False
    assert prepared.manifest["summary"] is None
    assert spy.calls == []


async def test_structured_summary_is_applied_when_over_budget() -> None:
    spy = _SpySummarizer()
    state = _long_state()
    original_ids = [m.id for m in state.messages]

    prepared: PreparedContext = await _engine(spy).prepare(state, _budget(400))

    assert prepared.compaction_applied is True
    assert prepared.estimated_tokens <= 400
    assert prepared.manifest["strategy"] == "structured_summary"
    assert prepared.manifest["degraded"] is False

    summary_entry = prepared.manifest["summary"]
    assert isinstance(summary_entry, dict)
    assert summary_entry["version"] == "spy-v1"
    assert summary_entry["summarized_count"] == len(spy.calls[0])
    assert summary_entry["summarized_count"] > 0
    assert sorted(prepared.manifest["omitted_message_ids"]) == sorted(
        summary_entry["summarized_message_ids"]
    )

    summary_message = next(
        m for m in prepared.messages if m.metadata.get("kind") == "compaction_summary"
    )
    assert summary_message.role == "system"
    assert summary_message.metadata["summary_version"] == "spy-v1"
    assert "汇总目标" in summary_message.content
    assert "已完成 A" in summary_message.content

    # 当前目标（最后一条 user）被保留为锚点，不在被摘要的旧消息里
    assert any(m.content == "最终目标" for m in prepared.messages)
    assert all(m.content != "最终目标" for m in spy.calls[0])

    # 原 state 不被改写
    assert [m.id for m in state.messages] == original_ids
    assert not any(m.metadata.get("kind") == "compaction_summary" for m in state.messages)


async def test_summary_receives_only_old_non_anchor_messages() -> None:
    spy = _SpySummarizer()
    state = _long_state()

    prepared = await _engine(spy, keep_recent=3).prepare(state, _budget(400))

    summarized_ids = [m.id for m in spy.calls[0]]
    assert "final_user" not in summarized_ids
    kept_ids = set(prepared.manifest["summary"]["retained_message_ids"])
    assert kept_ids.isdisjoint(summarized_ids)
    assert all(
        m.id in kept_ids for m in prepared.messages if m.id in {mm.id for mm in state.messages}
    )
    assert len(summarized_ids) + len(kept_ids) == len(state.messages)


async def test_recent_window_does_not_split_a_tool_call_pair() -> None:
    """最近窗口取整组：assistant 调用与紧随其后的 tool 结果一起保留。"""
    spy = _SpySummarizer()
    state = make_state(RunStatus.CREATED)
    state.append_message(_msg("user", "旧目标 " + "x" * 1000, message_id="old_user"))
    state.append_message(
        _msg(
            "assistant",
            "",
            message_id="pair_assistant",
            metadata={"tool_calls": [{"id": "call_pair", "name": "read_file", "arguments": {}}]},
        )
    )
    state.append_message(
        _msg(
            "tool",
            '{"status":"success"}',
            message_id="pair_tool",
            tool_call_id="call_pair",
        )
    )
    state.append_message(_msg("user", "当前目标", message_id="current_user"))

    prepared = await _engine(spy, keep_recent=2).prepare(state, _budget(200))

    ids = {m.id for m in prepared.messages}
    assert "pair_assistant" in ids
    assert "pair_tool" in ids
    assert "current_user" in ids
    assert prepared.manifest["strategy"] == "structured_summary"


# ---- 锚点 -----------------------------------------------------------------


async def test_unresolved_call_and_latest_error_are_anchored() -> None:
    spy = _SpySummarizer()
    state = make_state(RunStatus.CREATED)
    state.append_message(_msg("user", "最初目标 " + "x" * 200, message_id="old_user"))
    state.append_message(
        _msg(
            "assistant",
            "",
            message_id="err_assistant",
            metadata={"tool_calls": [{"id": "err_call", "name": "read_file", "arguments": {}}]},
        )
    )
    state.append_message(
        _msg(
            "tool",
            '{"status":"error","error":{"code":"execution_failed","message":"磁盘错误"}}',
            message_id="err_tool",
            tool_call_id="err_call",
        )
    )
    for index in range(8):
        state.append_message(_msg("user", f"中间{index} " + "m" * 200, message_id=f"mid_u{index}"))
        state.append_message(
            _msg("assistant", f"中间答复{index} " + "n" * 200, message_id=f"mid_a{index}")
        )
    state.append_message(
        _msg(
            "assistant",
            "",
            message_id="unresolved_assistant",
            metadata={
                "tool_calls": [{"id": "unresolved_call", "name": "read_file", "arguments": {}}]
            },
        )
    )
    state.append_message(_msg("user", "当前目标", message_id="current_user"))

    prepared = await _engine(spy, keep_recent=2).prepare(state, _budget(800))

    ids = {m.id for m in prepared.messages}
    assert "err_tool" in ids
    assert "err_assistant" in ids
    assert "unresolved_assistant" in ids
    assert "current_user" in ids
    summarized_ids = {m.id for m in spy.calls[0]}
    assert {"err_tool", "err_assistant", "unresolved_assistant", "current_user"}.isdisjoint(
        summarized_ids
    )
    assert prepared.manifest["degraded"] is False


# ---- 降级 -----------------------------------------------------------------


async def test_summarizer_error_falls_back_to_degraded_context() -> None:
    state = _long_state()

    prepared = await _engine(_RaisingSummarizer()).prepare(state, _budget(400))

    assert prepared.compaction_applied is True
    assert prepared.manifest["strategy"] == "conservative_fallback"
    assert prepared.manifest["degraded"] is True
    assert "summarizer_error:RuntimeError" in str(prepared.manifest["degradation_reason"])
    assert prepared.manifest["summary"] is None
    assert prepared.estimated_tokens <= 400
    assert not any(m.metadata.get("kind") == "compaction_summary" for m in prepared.messages)
    # 当前目标作为锚点必须保留
    assert any(m.content == "最终目标" for m in prepared.messages)
    # 原 state 不被改写
    assert len(state.messages) == 25


async def test_summarizer_wrong_return_type_triggers_fallback() -> None:
    spy = _SpySummarizer(raw={"goal": "dict not allowed"})
    state = _long_state()

    prepared = await _engine(spy).prepare(state, _budget(400))

    assert prepared.manifest["strategy"] == "conservative_fallback"
    assert prepared.manifest["degraded"] is True
    assert "summarizer_error:TypeError" in str(prepared.manifest["degradation_reason"])


async def test_still_over_budget_after_fallback_raises_explicitly() -> None:
    state = _long_state()

    with pytest.raises(ContextBudgetExceeded) as excinfo:
        await _engine(_SpySummarizer()).prepare(state, _budget(5))

    assert excinfo.value.estimated_tokens > excinfo.value.available_tokens == 5


async def test_no_summarizer_configured_still_fails_explicitly() -> None:
    state = _long_state()

    with pytest.raises(ContextBudgetExceeded):
        await _engine(None).prepare(state, _budget(50))


# ---- 运行状态注入 ---------------------------------------------------------


async def test_facts_and_pending_approval_are_injected_into_context() -> None:
    state = make_state(RunStatus.RUNNING)
    state.record_fact("files_changed", ["a.py"])
    state.wait_for_approval("appr_7")
    state.append_message(make_message(content="问题"))

    prepared = await _engine(None).prepare(state, _budget(100_000))

    run_state = next(m for m in prepared.messages if m.metadata.get("kind") == "run_state")
    assert run_state.role == "system"
    assert "a.py" in run_state.content
    assert "appr_7" in run_state.content


async def test_valid_summary_that_still_does_not_fit_degrades() -> None:
    spy = _SpySummarizer(SummaryFields(goal="g" * 5000))
    state = _long_state()

    prepared = await _engine(spy).prepare(state, _budget(400))

    assert prepared.manifest["strategy"] == "conservative_fallback"
    assert prepared.manifest["degraded"] is True
    assert prepared.manifest["degradation_reason"] == "still_over_budget_after_summary"
    assert prepared.manifest["summary"] is None
    assert prepared.estimated_tokens <= 400
    # 没有摘要的旧消息被省略时必须留下 id 记录
    assert prepared.manifest["omitted_message_ids"]
    assert any(m.content == "最终目标" for m in prepared.messages)


async def test_fallback_records_omitted_message_ids() -> None:
    state = _long_state()

    prepared = await _engine(_RaisingSummarizer()).prepare(state, _budget(400))

    omitted = prepared.manifest["omitted_message_ids"]
    final_ids = {m.id for m in prepared.messages}
    assert omitted
    assert all(message_id not in final_ids for message_id in omitted)
