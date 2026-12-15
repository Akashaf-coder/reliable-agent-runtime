"""沙箱接口与显式降级（M2-T6）：不伪装已隔离。"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from reliable_agent.application.services import AgentService
from reliable_agent.application.tool_registry import InMemoryToolRegistry
from reliable_agent.config import ConfigError, Settings
from reliable_agent.domain.context import PolicyContext, ToolContext
from reliable_agent.domain.messages import ToolCall
from reliable_agent.domain.policy import PolicyDecision, PolicyReason, PolicyResult
from reliable_agent.domain.protocols import Sandbox
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.tools import ToolResult
from reliable_agent.infrastructure.providers.fake import FakeProvider
from reliable_agent.infrastructure.sandbox import UnavailableSandbox
from tests.factories import make_tool_context


class _EchoTool:
    name = "echo"
    description = "回显"
    input_schema: Mapping[str, Any] = {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
        "additionalProperties": False,
    }
    risk = Risk.LOW
    side_effect = SideEffect.NONE

    async def execute(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        return ToolResult.success(ctx.tool_call_id, output=dict(arguments))


class _SpyPolicy:
    def __init__(self) -> None:
        self.contexts: list[PolicyContext] = []

    async def evaluate(self, call: ToolCall, ctx: PolicyContext) -> PolicyResult:
        self.contexts.append(ctx)
        return PolicyResult(PolicyDecision.ALLOW, PolicyReason.LOW_RISK_AUTO_ALLOWED, "spy")


class _AvailableSandbox:
    name = "fake-isolated"

    def probe(self) -> bool:
        return True


def test_unavailable_sandbox_reports_itself_unavailable() -> None:
    sandbox = UnavailableSandbox()

    assert sandbox.probe() is False
    assert sandbox.name == "unavailable"
    assert sandbox.reason
    assert isinstance(sandbox, Sandbox)


def test_available_sandbox_satisfies_protocol() -> None:
    assert isinstance(_AvailableSandbox(), Sandbox)


def _settings(**overrides: Any) -> Settings:
    data = Settings.from_env(environ={}).model_dump()
    data["sandbox"] = {"required": overrides.get("required", False)}
    return Settings.model_validate(data)


async def test_no_sandbox_means_policy_sees_unavailable(tmp_path: Path) -> None:
    policy = _SpyPolicy()
    registry = InMemoryToolRegistry(policy)
    registry.register(_EchoTool())
    ctx = make_tool_context(tmp_path)
    call = ToolCall(id=ctx.tool_call_id, name="echo", arguments={"text": "hi"})

    await registry.invoke(call, ctx)

    assert policy.contexts[0].sandbox_available is False
    assert registry.sandbox_available is False


async def test_unavailable_sandbox_is_reported_as_false(tmp_path: Path) -> None:
    policy = _SpyPolicy()
    registry = InMemoryToolRegistry(policy, sandbox=UnavailableSandbox())
    registry.register(_EchoTool())
    ctx = make_tool_context(tmp_path)
    call = ToolCall(id=ctx.tool_call_id, name="echo", arguments={"text": "hi"})

    await registry.invoke(call, ctx)

    assert policy.contexts[0].sandbox_available is False


async def test_available_sandbox_is_probed_and_reported(tmp_path: Path) -> None:
    policy = _SpyPolicy()
    registry = InMemoryToolRegistry(policy, sandbox=_AvailableSandbox())
    registry.register(_EchoTool())
    ctx = make_tool_context(tmp_path)
    call = ToolCall(id=ctx.tool_call_id, name="echo", arguments={"text": "hi"})

    await registry.invoke(call, ctx)

    assert registry.sandbox_available is True
    assert policy.contexts[0].sandbox_available is True


def test_required_sandbox_unavailable_fails_at_assembly(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="沙箱") as excinfo:
        AgentService(
            settings=_settings(required=True),
            workspace=tmp_path,
            provider=FakeProvider([]),
        )

    assert excinfo.value.field == "sandbox.required"


def test_required_sandbox_available_is_accepted(tmp_path: Path) -> None:
    service = AgentService(
        settings=_settings(required=True),
        workspace=tmp_path,
        provider=FakeProvider([]),
        sandbox=_AvailableSandbox(),
    )

    assert service.tools.sandbox_available is True


def test_optional_sandbox_unavailable_is_allowed(tmp_path: Path) -> None:
    service = AgentService(
        settings=_settings(),
        workspace=tmp_path,
        provider=FakeProvider([]),
        sandbox=UnavailableSandbox(),
    )

    assert service.tools.sandbox_available is False


def test_sandbox_required_is_loaded_from_toml(tmp_path: Path) -> None:
    config = tmp_path / "reliable-agent.toml"
    config.write_text("[sandbox]\nrequired = true\n", encoding="utf-8")

    settings = Settings.load(config, environ={})

    assert settings.sandbox.required is True


@pytest.mark.parametrize(("raw", "expected"), [("true", True), ("0", False), ("yes", True)])
def test_sandbox_required_from_env(raw: str, expected: bool) -> None:
    settings = Settings.from_env(environ={"RAR_SANDBOX_REQUIRED": raw})

    assert settings.sandbox.required is expected


def test_sandbox_required_rejects_non_boolean() -> None:
    with pytest.raises(ConfigError) as excinfo:
        Settings.from_env(environ={"RAR_SANDBOX_REQUIRED": "maybe"})

    assert excinfo.value.field == "required"


def test_default_sandbox_requirement_is_false() -> None:
    assert Settings.from_env(environ={}).sandbox.required is False
