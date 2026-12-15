"""DefaultContextEngine（M3-T4）：分层、预算、工具输出裁剪到 artifact。"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from reliable_agent.application.context_engine import (
    RUNTIME_INSTRUCTIONS,
    DefaultContextEngine,
)
from reliable_agent.application.token_estimator import HeuristicTokenEstimator
from reliable_agent.domain.context_engine import (
    PER_MESSAGE_OVERHEAD,
    ContextBudget,
    ContextEngine,
)
from reliable_agent.domain.errors import ContextBudgetExceeded
from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.domain.messages import Message
from reliable_agent.infrastructure.artifacts import InMemoryArtifactStore
from reliable_agent.infrastructure.instructions import FileInstructionsLoader
from tests.factories import make_message, make_state


def _budget(available: int) -> ContextBudget:
    return ContextBudget(
        max_input_tokens=available, reserved_output_tokens=0, safety_margin_tokens=0
    )


def _engine(tmp_path: Path, **kwargs: Any) -> tuple[DefaultContextEngine, InMemoryArtifactStore]:
    store = InMemoryArtifactStore()
    params: dict[str, Any] = {
        "estimator": HeuristicTokenEstimator(),
        "instructions_loader": FileInstructionsLoader(tmp_path),
        "artifact_store": store,
        "max_tool_output_tokens": 2000,
        "preview_chars": 50,
    }
    params.update(kwargs)
    return DefaultContextEngine(**params), store


def _state(messages: Sequence[Message] | None = None) -> Any:
    state = make_state()
    for message in messages if messages is not None else [make_message(content="问题")]:
        state.append_message(message)
    return state


def _tool_message(content: str, call_id: str = "call_1", **metadata: Any) -> Message:
    return Message(
        id=f"msg_{call_id}",
        role="tool",
        content=content,
        created_at=to_iso(utc_now()),
        tool_call_id=call_id,
        metadata=dict(metadata),
    )


def _assistant_call(call_id: str = "call_1") -> Message:
    return Message(
        id=f"msg_a_{call_id}",
        role="assistant",
        content="",
        created_at=to_iso(utc_now()),
        metadata={"tool_calls": [{"id": call_id, "name": "echo", "arguments": {}}]},
    )


# ---- 分层与协议 -----------------------------------------------------------


def test_engine_satisfies_protocol(tmp_path: Path) -> None:
    engine, _ = _engine(tmp_path)
    assert isinstance(engine, ContextEngine)


async def test_prepare_prepends_runtime_instructions(tmp_path: Path) -> None:
    engine, _ = _engine(tmp_path)
    state = _state()
    original_messages = list(state.messages)

    prepared = await engine.prepare(state, _budget(100_000))

    assert prepared.messages[0].role == "system"
    assert prepared.messages[0].content == RUNTIME_INSTRUCTIONS
    assert prepared.messages[0].metadata["kind"] == "runtime_instructions"
    assert prepared.messages[-1].content == "问题"
    assert prepared.compaction_applied is False
    # 纯函数：state.messages 不变
    assert state.messages == original_messages


async def test_project_instructions_are_injected_with_provenance(tmp_path: Path) -> None:
    raw = "先读规范，再改代码。".encode()
    (tmp_path / "AGENTS.md").write_bytes(raw)
    engine, _ = _engine(tmp_path)
    state = _state()

    prepared = await engine.prepare(state, _budget(100_000))

    project_message = prepared.messages[1]
    assert project_message.role == "system"
    assert project_message.content == raw.decode()
    assert project_message.metadata["kind"] == "project_instructions"
    assert project_message.metadata["source"] == "AGENTS.md"
    assert project_message.metadata["sha256"] == hashlib.sha256(raw).hexdigest()
    assert prepared.manifest["project_instructions"] == {
        "source": "AGENTS.md",
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size_bytes": len(raw),
    }


async def test_missing_project_instructions_only_adds_runtime(tmp_path: Path) -> None:
    engine, _ = _engine(tmp_path)
    state = _state()

    prepared = await engine.prepare(state, _budget(100_000))

    system_messages = [m for m in prepared.messages if m.role == "system"]
    assert len(system_messages) == 1
    assert prepared.manifest["project_instructions"] is None


async def test_tool_schemas_are_counted_in_the_budget(tmp_path: Path) -> None:
    schemas: Sequence[Mapping[str, Any]] = [
        {
            "name": "read_file",
            "description": "读取工作区内的 UTF-8 文本文件",
            "input_schema": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
                "additionalProperties": False,
            },
        }
    ]
    plain, _ = _engine(tmp_path)
    with_tools, _ = _engine(tmp_path, tool_schemas=schemas)
    state = _state()

    without = await plain.prepare(state, _budget(100_000))
    with_tool = await with_tools.prepare(state, _budget(100_000))

    assert without.manifest["tools_tokens"] == 0
    assert with_tool.manifest["tools_tokens"] > 0
    assert (
        with_tool.estimated_tokens == without.estimated_tokens + with_tool.manifest["tools_tokens"]
    )


async def test_manifest_records_estimator_and_budget(tmp_path: Path) -> None:
    engine, _ = _engine(tmp_path)
    state = _state()

    prepared = await engine.prepare(state, _budget(1000))

    assert prepared.manifest["estimator"] == "heuristic-v1"
    assert prepared.manifest["is_estimate"] is True
    assert prepared.manifest["budget"]["available_input_tokens"] == 1000
    assert prepared.manifest["strategy"] == "none"
    assert prepared.estimated_tokens == prepared.manifest["after_tokens"]


# ---- 工具输出裁剪 ---------------------------------------------------------


async def test_tool_output_over_per_message_limit_is_pruned(tmp_path: Path) -> None:
    engine, store = _engine(tmp_path, max_tool_output_tokens=50)
    long_content = "HEAD-" + "a" * 1000 + "SECRET-MIDDLE-" + "b" * 1000 + "-TAIL"
    state = _state(
        [
            make_message(content="读一下"),
            _assistant_call(),
            _tool_message(long_content),
        ]
    )
    original = list(state.messages)

    prepared = await engine.prepare(state, _budget(100_000))

    assert prepared.compaction_applied is True
    tool = next(m for m in prepared.messages if m.role == "tool")
    assert tool.metadata["pruned"] is True
    ref = tool.metadata["artifact_ref"]
    assert ref.startswith("artifact:")
    assert ref in tool.content
    assert "SECRET-MIDDLE" not in tool.content
    assert "HEAD-" in tool.content and "-TAIL" in tool.content
    assert await store.get(ref) == long_content.encode()
    assert state.messages == original  # 纯函数
    entry = prepared.manifest["pruned"][0]
    assert entry["artifact_ref"] == ref
    assert entry["original_tokens"] > entry["pruned_tokens"]
    assert prepared.manifest["strategy"] == "trim_tool_outputs"


async def test_tool_output_already_pruned_is_not_pruned_again(tmp_path: Path) -> None:
    engine, store = _engine(tmp_path, max_tool_output_tokens=50)
    state = _state(
        [
            make_message(content="读一下"),
            _assistant_call(),
            _tool_message("x" * 500, pruned=True, artifact_ref="artifact:" + "0" * 64),
        ]
    )

    prepared = await engine.prepare(state, _budget(100_000))

    assert prepared.compaction_applied is False
    assert prepared.manifest["pruned"] == []
    assert store is not None


async def test_budget_pressure_prunes_largest_tool_outputs_until_fits(tmp_path: Path) -> None:
    engine, store = _engine(tmp_path, max_tool_output_tokens=10_000)
    state = _state(
        [
            make_message(content="问题"),
            _assistant_call("call_1"),
            _tool_message("a" * 4000, "call_1"),
            _assistant_call("call_2"),
            _tool_message("b" * 400, "call_2"),
        ]
    )
    budget = _budget(500)

    prepared = await engine.prepare(state, budget)

    assert prepared.compaction_applied is True
    assert prepared.estimated_tokens <= budget.available_input_tokens
    pruned_call_ids = [entry["tool_call_id"] for entry in prepared.manifest["pruned"]]
    assert pruned_call_ids[0] == "call_1"
    assert prepared.messages[0].role == "system"
    # 至少第一个（最大的）工具消息被裁剪并可取回
    first_ref = prepared.manifest["pruned"][0]["artifact_ref"]
    assert await store.get(first_ref) == ("a" * 4000).encode()


async def test_over_budget_without_artifact_store_fails_explicitly(tmp_path: Path) -> None:
    engine = DefaultContextEngine(
        estimator=HeuristicTokenEstimator(),
        max_tool_output_tokens=10_000,
    )
    state = _state(
        [
            make_message(content="问题"),
            _assistant_call(),
            _tool_message("x" * 5000, "call_1"),
        ]
    )

    with pytest.raises(ContextBudgetExceeded) as excinfo:
        await engine.prepare(state, _budget(100))

    assert excinfo.value.estimated_tokens > excinfo.value.available_tokens == 100


async def test_over_budget_with_only_non_tool_messages_fails_explicitly(tmp_path: Path) -> None:
    engine, _ = _engine(tmp_path)
    state = _state([make_message(content="很长的消息" * 500)])

    with pytest.raises(ContextBudgetExceeded, match="上下文超出预算"):
        await engine.prepare(state, _budget(100))


async def test_estimated_tokens_uses_message_overhead(tmp_path: Path) -> None:
    engine, _ = _engine(tmp_path)
    state = _state([make_message(content="hi")])

    prepared = await engine.prepare(state, _budget(1000))

    estimator = HeuristicTokenEstimator()
    expected = sum(estimator.estimate(m.content) + PER_MESSAGE_OVERHEAD for m in prepared.messages)
    assert prepared.estimated_tokens == expected
