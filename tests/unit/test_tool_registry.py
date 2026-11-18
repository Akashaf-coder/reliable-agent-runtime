"""工具注册表不变量（规范 §6.3）：唯一入口、策略门控、错误归一。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from reliable_agent.application.policy import StaticRiskPolicy
from reliable_agent.application.tool_registry import InMemoryToolRegistry
from reliable_agent.domain.context import PolicyContext, ToolContext
from reliable_agent.domain.digest import stable_digest
from reliable_agent.domain.errors import DomainValidationError, ErrorCode
from reliable_agent.domain.messages import ToolCall
from reliable_agent.domain.policy import PolicyDecision, PolicyReason, PolicyResult
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.tools import Tool, ToolResult, ToolResultStatus
from tests.factories import make_approval, make_tool_context

# 与 factories.make_tool_context 的 tool_call_id 保持一致。
CALL_ID = "call_test"


class _StubTool:
    name = "echo"
    description = "把参数原样返回"
    input_schema: Mapping[str, Any] = {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
        "additionalProperties": False,
    }
    risk = Risk.LOW
    side_effect = SideEffect.NONE

    def __init__(self) -> None:
        self.calls: list[Mapping[str, Any]] = []

    async def execute(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls.append(arguments)
        return ToolResult.success(ctx.tool_call_id, output=dict(arguments))


class _FixedPolicy:
    def __init__(self, decision: PolicyDecision, reason: PolicyReason) -> None:
        self.decision = decision
        self.reason = reason
        self.contexts: list[PolicyContext] = []

    async def evaluate(self, call: ToolCall, ctx: PolicyContext) -> PolicyResult:
        self.contexts.append(ctx)
        return PolicyResult(self.decision, self.reason, f"固定决策 {self.decision.value}")


def _registry(policy: Any = None) -> InMemoryToolRegistry:
    return InMemoryToolRegistry(policy or StaticRiskPolicy())


def _call(arguments: Mapping[str, Any] | None = None, name: str = "echo") -> ToolCall:
    return ToolCall(id=CALL_ID, name=name, arguments=dict(arguments or {"text": "hi"}))


def test_register_and_expose() -> None:
    registry = _registry()
    tool = _StubTool()
    registry.register(tool)

    assert len(registry) == 1
    assert "echo" in registry
    assert registry.names() == ("echo",)
    assert registry.get("echo") is tool


def test_schemas_follow_spec_shape() -> None:
    registry = _registry()
    registry.register(_StubTool())

    schema = registry.schemas()[0]
    assert set(schema) == {"name", "description", "input_schema", "risk", "side_effect"}
    assert schema["risk"] == "low"
    assert schema["side_effect"] == "none"
    assert schema["input_schema"]["additionalProperties"] is False


def test_duplicate_name_fails_immediately() -> None:
    registry = _registry()
    registry.register(_StubTool())

    with pytest.raises(DomainValidationError, match="重复注册"):
        registry.register(_StubTool())


@pytest.mark.parametrize("bad_name", ["", "Echo", "echo-x", "1echo", "a" * 65, "echo tool"])
def test_invalid_tool_name_rejected(bad_name: str) -> None:
    registry = _registry()

    class _BadNameTool(_StubTool):
        name = bad_name

    with pytest.raises(DomainValidationError, match="非法工具名"):
        registry.register(_BadNameTool())


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "properties": {}},
        {"type": "string", "additionalProperties": False},
        {
            "type": "object",
            "properties": {"nested": {"$ref": "#/$defs/X"}},
            "additionalProperties": False,
        },
    ],
)
def test_model_facing_schema_guards(schema: Mapping[str, Any]) -> None:
    registry = _registry()

    class _BadSchemaTool(_StubTool):
        input_schema = schema

    with pytest.raises(DomainValidationError):
        registry.register(_BadSchemaTool())


async def test_unknown_tool_returns_structured_result(tmp_path: Path) -> None:
    registry = _registry()
    registry.register(_StubTool())

    result = await registry.invoke(
        ToolCall(id=CALL_ID, name="missing", arguments={}),
        make_tool_context(tmp_path),
    )

    assert result.status is ToolResultStatus.ERROR
    assert result.error is not None
    assert result.error.code is ErrorCode.TOOL_NOT_FOUND
    assert result.metadata["available_tools"] == ["echo"]


async def test_policy_deny_prevents_execution(tmp_path: Path) -> None:
    tool = _StubTool()
    registry = InMemoryToolRegistry(_FixedPolicy(PolicyDecision.DENY, PolicyReason.RISK_DENIED))
    registry.register(tool)

    result = await registry.invoke(_call(), make_tool_context(tmp_path))

    assert tool.calls == []
    assert result.status is ToolResultStatus.DENIED
    assert result.error is not None
    assert result.error.code is ErrorCode.PERMISSION_DENIED
    assert result.metadata["policy"] == "risk_denied"


async def test_policy_require_approval_does_not_execute(tmp_path: Path) -> None:
    tool = _StubTool()
    registry = InMemoryToolRegistry(
        _FixedPolicy(PolicyDecision.REQUIRE_APPROVAL, PolicyReason.RISK_REQUIRES_APPROVAL)
    )
    registry.register(tool)

    result = await registry.invoke(_call(), make_tool_context(tmp_path))

    assert tool.calls == []
    assert result.error is not None
    assert result.error.code is ErrorCode.APPROVAL_REQUIRED


async def test_policy_allow_executes(tmp_path: Path) -> None:
    tool = _StubTool()
    registry = InMemoryToolRegistry(
        _FixedPolicy(PolicyDecision.ALLOW, PolicyReason.LOW_RISK_AUTO_ALLOWED)
    )
    registry.register(tool)

    result = await registry.invoke(_call({"text": "hi"}), make_tool_context(tmp_path))

    assert tool.calls == [{"text": "hi"}]
    assert result.status is ToolResultStatus.SUCCESS


async def test_policy_receives_stable_args_digest(tmp_path: Path) -> None:
    policy = _FixedPolicy(PolicyDecision.ALLOW, PolicyReason.LOW_RISK_AUTO_ALLOWED)
    registry = InMemoryToolRegistry(policy)
    registry.register(_StubTool())

    arguments = {"text": "hi", "b": 2, "a": 1}
    await registry.invoke(_call(arguments), make_tool_context(tmp_path))

    assert policy.contexts[0].args_digest == stable_digest(dict(arguments))


async def test_ctx_and_call_id_must_match(tmp_path: Path) -> None:
    registry = _registry()
    registry.register(_StubTool())

    with pytest.raises(DomainValidationError, match="tool_call_id"):
        await registry.invoke(
            ToolCall(id="call_other", name="echo", arguments={}),
            make_tool_context(tmp_path),
        )


def test_real_read_only_tools_are_low_risk() -> None:
    from reliable_agent.infrastructure.tools import ReadFileTool, SearchTextTool

    registry = _registry()
    registry.register(ReadFileTool())
    registry.register(SearchTextTool())

    assert all(schema["risk"] == "low" for schema in registry.schemas())
    assert isinstance(registry.get("read_file"), Tool)


class _SpyPolicy:
    def __init__(self) -> None:
        self.contexts: list[PolicyContext] = []

    async def evaluate(self, call: ToolCall, ctx: PolicyContext) -> PolicyResult:
        self.contexts.append(ctx)
        return PolicyResult(PolicyDecision.ALLOW, PolicyReason.LOW_RISK_AUTO_ALLOWED, "spy")


async def test_approvals_are_forwarded_to_policy(tmp_path: Path) -> None:
    """循环把授权放进 ToolContext，注册表必须原样透传给 PolicyContext（ADR-0006 §3）。"""
    policy = _SpyPolicy()
    registry = InMemoryToolRegistry(policy)
    registry.register(_StubTool())
    approval = make_approval(tool_call_id=CALL_ID, args={"text": "hi"})
    ctx = replace(make_tool_context(tmp_path), approvals=(approval,))

    await registry.invoke(_call({"text": "hi"}), ctx)

    forwarded = policy.contexts[0]
    assert forwarded.grants == (approval,)
    assert forwarded.has_grant_for(CALL_ID) is True


async def test_grant_for_different_arguments_is_not_matched(tmp_path: Path) -> None:
    policy = _SpyPolicy()
    registry = InMemoryToolRegistry(policy)
    registry.register(_StubTool())
    approval = make_approval(tool_call_id=CALL_ID, args={"text": "other"})
    ctx = replace(make_tool_context(tmp_path), approvals=(approval,))

    await registry.invoke(_call({"text": "hi"}), ctx)

    assert policy.contexts[0].has_grant_for(CALL_ID) is False
