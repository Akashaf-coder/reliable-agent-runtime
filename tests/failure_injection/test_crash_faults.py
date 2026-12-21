"""M4-T8：崩溃点故障注入（ADR-0008 §7）。

用 `Crash(BaseException)` 在指定点中断循环（不走业务异常处理、不写终态），验证
最后一次 commit 的权威状态与 resume 后的行为：不重复副作用、只读可重试、
未知副作用转人工且不重放。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from reliable_agent.application.agent_loop import DefaultAgentLoop
from reliable_agent.application.approvers import ScriptedApprover
from reliable_agent.application.context_engine import DefaultContextEngine
from reliable_agent.application.policy import StaticRiskPolicy
from reliable_agent.application.resume import resume_conversation
from reliable_agent.application.summarizer import DeterministicSummarizer
from reliable_agent.application.token_estimator import HeuristicTokenEstimator
from reliable_agent.application.tool_registry import InMemoryToolRegistry
from reliable_agent.domain.approval import ApprovalDecision
from reliable_agent.domain.context import ToolContext
from reliable_agent.domain.context_engine import ContextBudget
from reliable_agent.domain.messages import ModelRequest, ModelResponse, ToolCall
from reliable_agent.domain.persistence import ClaimOutcome
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.state import (
    ConversationState,
    RunLimits,
    RunStatus,
    RunTermination,
)
from reliable_agent.domain.tools import ToolResult
from reliable_agent.infrastructure.persistence import (
    SqliteConversationGuard,
    SqlitePersistence,
)
from reliable_agent.infrastructure.providers.fake import FakeProvider, text_step, tool_step
from tests.factories import make_message

CONV = "conv_crash"
RUN = "run_crash"


class Crash(BaseException):
    """模拟进程在两点之间消失：不是业务异常，不进入 FAILED 收尾。"""


class _Tool:
    name = "echo_tool"
    description = "回显"
    input_schema: Mapping[str, Any] = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "additionalProperties": False,
    }
    risk = Risk.LOW
    side_effect = SideEffect.NONE

    def __init__(self, *, crash_once: bool = False, output: str = "ok") -> None:
        self.calls: list[dict[str, Any]] = []
        self._crash_once = crash_once
        self._output = output

    async def execute(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls.append(dict(arguments))
        if self._crash_once:
            self._crash_once = False
            raise Crash("tool execution crashed")
        return ToolResult.success(ctx.tool_call_id, output={"echo": self._output})


class _WriteTool(_Tool):
    name = "write_tool"
    side_effect = SideEffect.LOCAL_WRITE


class _MediumTool(_Tool):
    name = "medium_tool"
    risk = Risk.MEDIUM


class _CrashOnSecondProvider:
    """第一次正常返回工具调用；第二次在 provider.complete 内崩溃。"""

    name = "crash-on-second"

    def __init__(self, inner: FakeProvider) -> None:
        self._inner = inner
        self.calls = 0

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        if self.calls == 2:
            raise Crash("provider crashed mid-call")
        return await self._inner.complete(request)


class _CrashProvider:
    name = "crashing"

    async def complete(self, request: ModelRequest) -> ModelResponse:
        raise Crash("provider crashed before response")


def _registry(*tools: _Tool) -> InMemoryToolRegistry:
    registry = InMemoryToolRegistry(StaticRiskPolicy())
    for tool in tools:
        registry.register(tool)
    return registry


async def _open(tmp_path: Path) -> SqlitePersistence:
    persistence = SqlitePersistence(tmp_path / "state.db")
    await persistence.initialize()
    return persistence


def _state() -> ConversationState:
    state = ConversationState(conversation_id=CONV, run_id=RUN)
    state.append_message(make_message(content="问题", role="user"))
    return state


def _loop(
    tmp_path: Path,
    persistence: SqlitePersistence,
    provider: Any,
    registry: InMemoryToolRegistry,
    *,
    approver: Any = None,
    context_engine: DefaultContextEngine | None = None,
) -> DefaultAgentLoop:
    return DefaultAgentLoop(
        provider=provider,
        tools=registry,
        guard=SqliteConversationGuard(persistence),
        workspace_root=tmp_path,
        model="test-model",
        approver=approver,
        persistence=persistence,
        context_engine=context_engine,
        context_budget=ContextBudget(300, 0, 0) if context_engine is not None else None,
    )


def _limits() -> RunLimits:
    return RunLimits(max_steps=5, deadline_seconds=30)


def _rows(path: Path, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        return list(connection.execute(sql, params).fetchall())
    finally:
        connection.close()


async def test_crash_after_model_intent_committed_reinvokes_model(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    loop = _loop(tmp_path, persistence, _CrashProvider(), _registry(_Tool()))
    state = _state()

    with pytest.raises(Crash):
        await loop.run(state, _limits())

    types = [
        r["event_type"]
        for r in _rows(tmp_path / "state.db", "SELECT event_type FROM event ORDER BY seq")
    ]
    assert types[-1] == "model.requested"
    loaded = await persistence.load(CONV)
    assert loaded is not None and loaded.status is RunStatus.RUNNING
    assert [m.role for m in loaded.messages] == ["user"]

    provider2 = FakeProvider([text_step("recovered after model intent")])
    outcome = await resume_conversation(
        persistence,
        CONV,
        loop=_loop(tmp_path, persistence, provider2, _registry(_Tool())),
        limits=_limits(),
    )
    assert outcome.result is not None and outcome.result.text == "recovered after model intent"
    assert len(provider2.requests) == 1
    assert outcome.state.status is RunStatus.COMPLETED


async def test_crash_after_model_response_before_commit_repeats_that_step(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    loop = _loop(
        tmp_path, persistence, FakeProvider([text_step("lost response")]), _registry(_Tool())
    )

    def crash_append(state: ConversationState, response: ModelResponse) -> None:
        raise Crash("after response, before append/commit")

    loop._append_assistant_message = crash_append  # type: ignore[method-assign]
    with pytest.raises(Crash):
        await loop.run(_state(), _limits())

    loaded = await persistence.load(CONV)
    assert loaded is not None and loaded.status is RunStatus.RUNNING
    assert [m.role for m in loaded.messages] == ["user"]  # 响应未提交
    types = [
        r["event_type"]
        for r in _rows(tmp_path / "state.db", "SELECT event_type FROM event ORDER BY seq")
    ]
    assert "model.responded" not in types
    assert types[-1] == "model.requested"

    provider2 = FakeProvider([text_step("recovered response")])
    outcome = await resume_conversation(
        persistence,
        CONV,
        loop=_loop(tmp_path, persistence, provider2, _registry(_Tool())),
        limits=_limits(),
    )
    assert outcome.result is not None and outcome.result.text == "recovered response"
    assert len(provider2.requests) == 1
    assert outcome.state.status is RunStatus.COMPLETED


async def test_crash_before_claim_leaves_no_claim_and_resumes_normally(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    tool = _Tool()
    registry = _registry(tool)
    provider = FakeProvider(
        [tool_step(ToolCall(id="call_before", name="echo_tool", arguments={"path": "a"}))]
    )
    loop = _loop(tmp_path, persistence, provider, registry)

    async def crash(*args: Any, **kwargs: Any) -> ToolResult:
        raise Crash("crashed before claim")

    loop._execute_with_claim = crash  # type: ignore[method-assign]
    with pytest.raises(Crash):
        await loop.run(_state(), _limits())

    assert _rows(tmp_path / "state.db", "SELECT COUNT(*) AS n FROM tool_call")[0]["n"] == 0
    loaded = await persistence.load(CONV)
    assert loaded is not None and loaded.status is RunStatus.RUNNING
    assert loaded.messages[-1].role == "assistant"

    provider2 = FakeProvider([text_step("ran after claim-before crash")])
    outcome = await resume_conversation(
        persistence,
        CONV,
        loop=_loop(tmp_path, persistence, provider2, registry),
        limits=_limits(),
    )
    assert outcome.result is not None and outcome.result.termination is RunTermination.FINAL_ANSWER
    assert tool.calls == [{"path": "a"}]
    claim = await persistence.lookup_claim("call_before")
    assert claim is not None and claim.outcome is ClaimOutcome.ALREADY_SUCCEEDED
    assert claim.record.attempts == 0


async def test_crash_after_claim_for_read_only_tool_reclaims_and_retries(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    tool = _Tool(crash_once=True)
    registry = _registry(tool)
    provider = FakeProvider(
        [tool_step(ToolCall(id="call_ro", name="echo_tool", arguments={"path": "a"}))]
    )
    loop = _loop(tmp_path, persistence, provider, registry)

    with pytest.raises(Crash):
        await loop.run(_state(), _limits())

    claim = await persistence.lookup_claim("call_ro")
    assert claim is not None and claim.outcome is ClaimOutcome.ALREADY_CLAIMED
    loaded = await persistence.load(CONV)
    assert loaded is not None and loaded.status is RunStatus.RUNNING
    assert loaded.messages[-1].role == "assistant"  # tool message 尚未落库

    provider2 = FakeProvider([text_step("retried after crash")])
    outcome = await resume_conversation(
        persistence,
        CONV,
        loop=_loop(tmp_path, persistence, provider2, registry),
        limits=_limits(),
    )
    assert outcome.result is not None and outcome.result.text == "retried after crash"
    assert len(tool.calls) == 2  # 首次崩溃一次 + reclaim 重试一次
    done = await persistence.lookup_claim("call_ro")
    assert done is not None and done.record.attempts == 1
    assert outcome.state.status is RunStatus.COMPLETED


async def test_crash_after_claim_for_side_effect_tool_goes_manual_no_replay(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    tool = _WriteTool(crash_once=True)
    registry = _registry(tool)
    provider = FakeProvider(
        [tool_step(ToolCall(id="call_side", name="write_tool", arguments={"path": "w"}))]
    )
    loop = _loop(
        tmp_path,
        persistence,
        provider,
        registry,
        approver=ScriptedApprover([ApprovalDecision.APPROVED]),
    )

    with pytest.raises(Crash):
        await loop.run(_state(), _limits())
    assert len(tool.calls) == 1

    provider2 = FakeProvider([text_step("must not run")])
    outcome = await resume_conversation(
        persistence,
        CONV,
        loop=_loop(tmp_path, persistence, provider2, registry),
        limits=_limits(),
    )
    assert outcome.manual_intervention_required is True
    assert outcome.result is None
    assert outcome.unknown_outcome_call_ids == ("call_side",)
    assert len(tool.calls) == 1  # 不重放
    assert provider2.requests == ()
    loaded = await persistence.load(CONV)
    assert loaded is not None
    assert loaded.status is RunStatus.WAITING_APPROVAL
    assert loaded.pending_approval == "call_side"
    claim = await persistence.lookup_claim("call_side")
    assert claim is not None and claim.outcome is ClaimOutcome.UNKNOWN_OUTCOME
    types = [
        r["event_type"]
        for r in _rows(tmp_path / "state.db", "SELECT event_type FROM event ORDER BY seq")
    ]
    assert "tool.unknown_outcome" in types


async def test_crash_after_complete_before_tool_message_reuses_stored_result(
    tmp_path: Path,
) -> None:
    persistence = await _open(tmp_path)
    tool = _Tool()
    registry = _registry(tool)
    provider = FakeProvider(
        [tool_step(ToolCall(id="call_done", name="echo_tool", arguments={"path": "a"}))]
    )
    loop = _loop(tmp_path, persistence, provider, registry)

    def crash_append(state: ConversationState, call: ToolCall, result: ToolResult) -> None:
        raise Crash("after complete, before tool message commit")

    loop._append_tool_message = crash_append  # type: ignore[method-assign]
    with pytest.raises(Crash):
        await loop.run(_state(), _limits())

    claim = await persistence.lookup_claim("call_done")
    assert claim is not None and claim.outcome is ClaimOutcome.ALREADY_SUCCEEDED
    loaded = await persistence.load(CONV)
    assert loaded is not None and loaded.messages[-1].role == "assistant"

    provider2 = FakeProvider([text_step("reused result after crash")])
    outcome = await resume_conversation(
        persistence,
        CONV,
        loop=_loop(tmp_path, persistence, provider2, registry),
        limits=_limits(),
    )
    assert outcome.result is not None and outcome.result.text == "reused result after crash"
    assert len(tool.calls) == 1  # 没有重复执行
    assert outcome.state.status is RunStatus.COMPLETED
    types = [
        r["event_type"]
        for r in _rows(tmp_path / "state.db", "SELECT event_type FROM event ORDER BY seq")
    ]
    assert "tool.completed" in types


async def test_completed_side_effect_result_is_not_replayed_after_crash(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    tool = _WriteTool()
    registry = _registry(tool)
    provider = FakeProvider(
        [tool_step(ToolCall(id="call_side_done", name="write_tool", arguments={"path": "w"}))]
    )
    loop = _loop(
        tmp_path,
        persistence,
        provider,
        registry,
        approver=ScriptedApprover([ApprovalDecision.APPROVED]),
    )

    def crash_append(state: ConversationState, call: ToolCall, result: ToolResult) -> None:
        raise Crash("after side-effect complete, before tool message commit")

    loop._append_tool_message = crash_append  # type: ignore[method-assign]
    with pytest.raises(Crash):
        await loop.run(_state(), _limits())

    claim = await persistence.lookup_claim("call_side_done")
    assert claim is not None and claim.outcome is ClaimOutcome.ALREADY_SUCCEEDED
    assert len(tool.calls) == 1

    approver2 = ScriptedApprover([ApprovalDecision.DENIED])
    provider2 = FakeProvider([text_step("side effect recorded once")])
    outcome = await resume_conversation(
        persistence,
        CONV,
        loop=_loop(tmp_path, persistence, provider2, registry, approver=approver2),
        limits=_limits(),
    )
    assert outcome.result is not None and outcome.result.text == "side effect recorded once"
    assert len(tool.calls) == 1  # 已成功记录的副作用调用不重复执行
    assert approver2.requests == []
    assert outcome.state.status is RunStatus.COMPLETED


async def test_crash_after_approval_before_claim_reuses_saved_approval(tmp_path: Path) -> None:
    persistence = await _open(tmp_path)
    tool = _MediumTool()
    registry = _registry(tool)
    provider = FakeProvider(
        [tool_step(ToolCall(id="call_med", name="medium_tool", arguments={"path": "a"}))]
    )
    approver1 = ScriptedApprover([ApprovalDecision.APPROVED])
    loop = _loop(tmp_path, persistence, provider, registry, approver=approver1)

    async def crash_before_execute(*args: Any, **kwargs: Any) -> ToolResult:
        raise Crash("after approval record, before claim")

    loop._execute_with_claim = crash_before_execute  # type: ignore[method-assign]
    with pytest.raises(Crash):
        await loop.run(_state(), _limits())

    assert len(approver1.requests) == 1
    assert len(await persistence.list_approvals(RUN)) == 1
    assert _rows(tmp_path / "state.db", "SELECT COUNT(*) AS n FROM tool_call")[0]["n"] == 0

    approver2 = ScriptedApprover([ApprovalDecision.DENIED])
    provider2 = FakeProvider([text_step("approved across crash")])
    outcome = await resume_conversation(
        persistence,
        CONV,
        loop=_loop(tmp_path, persistence, provider2, registry, approver=approver2),
        limits=_limits(),
    )
    assert outcome.result is not None and outcome.result.text == "approved across crash"
    assert approver2.requests == []  # 记录了 Approval，不重复问
    assert tool.calls == [{"path": "a"}]


async def test_crash_after_compaction_commit_keeps_manifest_and_context_rebuilds(
    tmp_path: Path,
) -> None:
    persistence = await _open(tmp_path)
    tool = _Tool(output="x" * 1500)
    registry = _registry(tool)
    engine = DefaultContextEngine(
        estimator=HeuristicTokenEstimator(),
        artifact_store=None,
        tool_schemas=registry.schemas,
        summarizer=DeterministicSummarizer(),
        max_tool_output_tokens=100_000,
    )
    provider = _CrashOnSecondProvider(
        FakeProvider(
            [
                tool_step(ToolCall(id="call_ctx", name="echo_tool", arguments={"path": "a"})),
                text_step("recovered after compaction"),
            ]
        )
    )
    loop = _loop(tmp_path, persistence, provider, registry, context_engine=engine)

    with pytest.raises(Crash):
        await loop.run(_state(), _limits())

    types = [
        r["event_type"]
        for r in _rows(tmp_path / "state.db", "SELECT event_type FROM event ORDER BY seq")
    ]
    assert "context.compacted" in types
    compacted = _rows(
        tmp_path / "state.db",
        "SELECT attributes_json FROM event WHERE event_type = 'context.compacted' "
        "ORDER BY seq DESC LIMIT 1",
    )[0]
    manifest = json.loads(compacted["attributes_json"])
    assert manifest["strategy"] in {
        "trim_tool_outputs",
        "structured_summary",
        "conservative_fallback",
    }
    assert manifest["after_tokens"] <= manifest["budget"]["available_input_tokens"]
    loaded = await persistence.load(CONV)
    assert loaded is not None and loaded.status is RunStatus.RUNNING

    provider2 = FakeProvider([text_step("recovered after compaction")])
    outcome = await resume_conversation(
        persistence,
        CONV,
        loop=_loop(tmp_path, persistence, provider2, registry, context_engine=engine),
        limits=_limits(),
    )
    assert outcome.result is not None and outcome.result.text == "recovered after compaction"
    assert outcome.state.status is RunStatus.COMPLETED
