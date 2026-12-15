"""AgentLoop 接入 ContextEngine（M3-T4）。"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from reliable_agent.application.agent_loop import DefaultAgentLoop
from reliable_agent.application.context_engine import DefaultContextEngine
from reliable_agent.application.conversation_guard import InMemoryConversationGuard
from reliable_agent.application.event_sinks import InMemoryEventSink
from reliable_agent.application.policy import StaticRiskPolicy
from reliable_agent.application.token_estimator import HeuristicTokenEstimator
from reliable_agent.application.tool_registry import InMemoryToolRegistry
from reliable_agent.domain.context import ToolContext
from reliable_agent.domain.context_engine import ContextBudget
from reliable_agent.domain.errors import ErrorCode
from reliable_agent.domain.events import EventType
from reliable_agent.domain.messages import ToolCall
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.state import ConversationState, RunLimits, RunStatus, RunTermination
from reliable_agent.domain.tools import ToolResult
from reliable_agent.infrastructure.artifacts import InMemoryArtifactStore
from reliable_agent.infrastructure.providers.fake import FakeProvider, text_step, tool_step
from tests.factories import make_message, make_state


class _LongTool:
    name = "read_long"
    description = "返回很长的内容"
    input_schema: Mapping[str, Any] = {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }
    risk = Risk.LOW
    side_effect = SideEffect.NONE

    def __init__(self, content: str) -> None:
        self.content = content

    async def execute(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        return ToolResult.success(ctx.tool_call_id, output={"data": self.content})


def _state() -> ConversationState:
    state = make_state(RunStatus.CREATED)
    state.append_message(make_message(content="读一下长内容"))
    return state


def _build_loop(
    tmp_path: Path,
    *,
    content: str,
    events: InMemoryEventSink,
    budget: ContextBudget | None = None,
    max_tool_output_tokens: int = 20,
    preview_chars: int = 10,
) -> tuple[DefaultAgentLoop, DefaultContextEngine, InMemoryArtifactStore]:
    registry = InMemoryToolRegistry(StaticRiskPolicy())
    registry.register(_LongTool(content))
    store = InMemoryArtifactStore()
    engine = DefaultContextEngine(
        estimator=HeuristicTokenEstimator(),
        artifact_store=store,
        tool_schemas=registry.schemas,
        max_tool_output_tokens=max_tool_output_tokens,
        preview_chars=preview_chars,
    )
    loop = DefaultAgentLoop(
        provider=FakeProvider(
            [
                tool_step(ToolCall(id="call_read", name="read_long", arguments={})),
                text_step("读完了"),
            ]
        ),
        tools=registry,
        guard=InMemoryConversationGuard(),
        workspace_root=tmp_path,
        model="test-model",
        events=events,
        context_engine=engine,
        context_budget=budget or ContextBudget(100_000, 0, 0),
    )
    return loop, engine, store


async def test_loop_uses_prepared_messages_and_emits_compacted_event(tmp_path: Path) -> None:
    events = InMemoryEventSink()
    secret = "A" * 300 + "TOP-SECRET-MIDDLE" + "B" * 300
    loop, _, store = _build_loop(tmp_path, content=secret, events=events)
    state = _state()

    result = await loop.run(state, RunLimits(max_steps=4))

    assert result.termination is RunTermination.FINAL_ANSWER

    provider = loop._provider
    assert isinstance(provider, FakeProvider)
    assert len(provider.requests) == 2
    first = provider.requests[0]
    assert first.messages[0].role == "system"
    assert first.messages[0].metadata["kind"] == "runtime_instructions"

    second = provider.requests[1]
    tool_messages = [m for m in second.messages if m.role == "tool"]
    assert tool_messages
    assert "artifact:" in tool_messages[0].content
    assert "TOP-SECRET-MIDDLE" not in tool_messages[0].content
    assert tool_messages[0].metadata["pruned"] is True

    # 状态里的原始消息未被改写（纯函数）
    tool_in_state = next(m for m in state.messages if m.role == "tool")
    assert "TOP-SECRET-MIDDLE" in tool_in_state.content

    compacted_events = events.of_type(EventType.CONTEXT_COMPACTED)
    assert len(compacted_events) == 1
    manifest = compacted_events[0].attributes
    assert manifest["strategy"] == "trim_tool_outputs"
    pruned = manifest["pruned"]
    assert isinstance(pruned, list) and pruned
    ref = pruned[0]["artifact_ref"]
    assert await store.get(ref) == tool_in_state.content.encode()
    assert "TOP-SECRET-MIDDLE" not in str(dict(manifest))


async def test_under_budget_does_not_emit_compacted_event(tmp_path: Path) -> None:
    events = InMemoryEventSink()
    loop, _, store = _build_loop(
        tmp_path,
        content="short",
        events=events,
        max_tool_output_tokens=10_000,
    )
    state = _state()

    result = await loop.run(state, RunLimits(max_steps=4))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert not events.of_type(EventType.CONTEXT_COMPACTED)
    assert store is not None


async def test_budget_exceeded_fails_the_run_explicitly(tmp_path: Path) -> None:
    events = InMemoryEventSink()
    registry = InMemoryToolRegistry(StaticRiskPolicy())
    engine = DefaultContextEngine(estimator=HeuristicTokenEstimator())
    loop = DefaultAgentLoop(
        provider=FakeProvider([text_step("ok")]),
        tools=registry,
        guard=InMemoryConversationGuard(),
        workspace_root=tmp_path,
        model="test-model",
        events=events,
        context_engine=engine,
        context_budget=ContextBudget(5, 0, 0),
    )
    state = make_state(RunStatus.CREATED)
    state.append_message(make_message(content="很长很长的问题" * 50))

    result = await loop.run(state, RunLimits(max_steps=2))

    assert result.termination is RunTermination.FAILED
    assert result.error_code is ErrorCode.INTERNAL_ERROR
    assert "上下文超出预算" in (result.error_message or "")
    assert state.status is RunStatus.FAILED


def test_context_engine_requires_budget(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="context_budget"):
        DefaultAgentLoop(
            provider=FakeProvider([]),
            tools=InMemoryToolRegistry(StaticRiskPolicy()),
            guard=InMemoryConversationGuard(),
            workspace_root=tmp_path,
            model="test-model",
            context_engine=DefaultContextEngine(estimator=HeuristicTokenEstimator()),
        )
