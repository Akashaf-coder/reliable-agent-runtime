"""端到端：用 FakeProvider 驱动真实的只读工具完成一次问答（M1 验收第 1、2 条）。"""

from __future__ import annotations

from pathlib import Path

from reliable_agent.application.agent_loop import DefaultAgentLoop
from reliable_agent.application.conversation_guard import InMemoryConversationGuard
from reliable_agent.application.event_sinks import InMemoryEventSink
from reliable_agent.application.policy import StaticRiskPolicy
from reliable_agent.application.tool_registry import InMemoryToolRegistry
from reliable_agent.domain.events import EventType
from reliable_agent.domain.messages import ToolCall
from reliable_agent.domain.state import ConversationState, RunLimits, RunStatus, RunTermination
from reliable_agent.infrastructure.providers.fake import FakeProvider, text_step, tool_step
from reliable_agent.infrastructure.tools import ReadFileTool, SearchTextTool
from tests.factories import make_message, make_state


def _workspace(root: Path) -> Path:
    (root / "config.py").write_text(
        "DEFAULT_HOST = 'localhost'\nDEFAULT_PORT = 8080\n", encoding="utf-8"
    )
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    return root


def _state(question: str) -> ConversationState:
    state = make_state(RunStatus.CREATED)
    state.append_message(make_message(content=question))
    return state


def _loop(provider: FakeProvider, workspace: Path, events: InMemoryEventSink) -> DefaultAgentLoop:
    registry = InMemoryToolRegistry(StaticRiskPolicy())
    registry.register(ReadFileTool())
    registry.register(SearchTextTool())
    return DefaultAgentLoop(
        provider=provider,
        tools=registry,
        guard=InMemoryConversationGuard(),
        workspace_root=workspace,
        model="test-model",
        events=events,
    )


async def test_agent_reads_a_file_and_answers(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    events = InMemoryEventSink()
    provider = FakeProvider(
        [
            tool_step(ToolCall(id="call_read", name="read_file", arguments={"path": "config.py"})),
            text_step("默认端口是 8080（来自 config.py 的 DEFAULT_PORT）"),
        ]
    )
    state = _state("配置里的默认端口是多少？")

    result = await _loop(provider, workspace, events).run(state, RunLimits(max_steps=5))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert "8080" in (result.text or "")
    assert state.status is RunStatus.COMPLETED

    tool_messages = [message for message in state.messages if message.role == "tool"]
    assert len(tool_messages) == 1
    assert "DEFAULT_PORT = 8080" in tool_messages[0].content

    # 第二次请求必须带上工具结果，模型才可能答对。
    second_request = provider.requests[1]
    assert second_request.messages[-1].role == "tool"
    assert second_request.messages[-1].tool_call_id == "call_read"

    assert events.types().count(EventType.TOOL_COMPLETED) == 1


async def test_agent_searches_then_reads(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    events = InMemoryEventSink()
    provider = FakeProvider(
        [
            tool_step(
                ToolCall(id="call_search", name="search_text", arguments={"query": "DEFAULT_PORT"})
            ),
            tool_step(ToolCall(id="call_read", name="read_file", arguments={"path": "config.py"})),
            text_step("端口常量定义在 config.py 第 2 行"),
        ]
    )
    state = _state("默认端口定义在哪？")

    result = await _loop(provider, workspace, events).run(state, RunLimits(max_steps=6))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert result.tool_calls == 2
    tool_messages = [message for message in state.messages if message.role == "tool"]
    assert [message.tool_call_id for message in tool_messages] == ["call_search", "call_read"]


async def test_loop_stops_at_step_budget_without_dangling_calls(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    events = InMemoryEventSink()
    provider = FakeProvider(
        [
            tool_step(ToolCall(id="call_read", name="read_file", arguments={"path": "config.py"}))
            for _ in range(4)
        ]
    )
    state = _state("一直读下去")

    result = await _loop(provider, workspace, events).run(state, RunLimits(max_steps=2))

    assert result.termination is RunTermination.MAX_STEPS
    assert result.status is RunStatus.LIMIT_REACHED
    assistant_calls = [
        call["id"]
        for message in state.messages
        if message.role == "assistant"
        for call in message.metadata.get("tool_calls", [])
    ]
    tool_results = [message.tool_call_id for message in state.messages if message.role == "tool"]
    assert assistant_calls == tool_results  # 每条调用都有且只有一条结果
