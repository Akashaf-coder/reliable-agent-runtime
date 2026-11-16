"""M1 静态策略：默认最小权限（规范 §8.1）。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from reliable_agent.application.policy import StaticRiskPolicy
from reliable_agent.domain.policy import PolicyDecision, PolicyReason, PolicyResult
from reliable_agent.domain.risk import Risk, SideEffect
from tests.factories import make_policy_context, make_tool_call

POLICY = StaticRiskPolicy()
CONFIGURED = StaticRiskPolicy(allowed_medium_tools=["run_command"])


async def _decide(tmp_path: Path, risk: Risk, side_effect: SideEffect) -> PolicyResult:
    ctx = replace(
        make_policy_context(tmp_path),
        declared_risk=risk,
        declared_side_effect=side_effect,
    )
    return await POLICY.evaluate(make_tool_call(), ctx)


@pytest.mark.parametrize(
    ("risk", "side_effect", "decision", "reason"),
    [
        (Risk.LOW, SideEffect.NONE, PolicyDecision.ALLOW, PolicyReason.LOW_RISK_AUTO_ALLOWED),
        (
            Risk.MEDIUM,
            SideEffect.NONE,
            PolicyDecision.REQUIRE_APPROVAL,
            PolicyReason.RISK_REQUIRES_APPROVAL,
        ),
        (
            Risk.LOW,
            SideEffect.LOCAL_WRITE,
            PolicyDecision.REQUIRE_APPROVAL,
            PolicyReason.RISK_REQUIRES_APPROVAL,
        ),
        (Risk.HIGH, SideEffect.NONE, PolicyDecision.DENY, PolicyReason.RISK_DENIED),
        (Risk.CRITICAL, SideEffect.NONE, PolicyDecision.DENY, PolicyReason.RISK_DENIED),
        (
            Risk.MEDIUM,
            SideEffect.EXTERNAL_WRITE,
            PolicyDecision.DENY,
            PolicyReason.SIDE_EFFECT_DENIED,
        ),
    ],
)
async def test_static_risk_table(
    tmp_path: Path,
    risk: Risk,
    side_effect: SideEffect,
    decision: PolicyDecision,
    reason: PolicyReason,
) -> None:
    result = await _decide(tmp_path, risk, side_effect)

    assert result.decision is decision
    assert result.reason_code is reason


async def test_decision_carries_tool_and_reason(tmp_path: Path) -> None:
    result = await _decide(tmp_path, Risk.HIGH, SideEffect.NONE)

    assert result.user_message
    assert result.constraints["tool"] == "read_file"
    assert result.allowed is False


async def test_allow_is_the_only_allowed_state(tmp_path: Path) -> None:
    allowed = await _decide(tmp_path, Risk.LOW, SideEffect.NONE)
    approval = await _decide(tmp_path, Risk.MEDIUM, SideEffect.NONE)

    assert allowed.allowed is True
    assert approval.allowed is False


async def test_configured_medium_tool_is_allowed(tmp_path: Path) -> None:
    """规范 §8.1：Medium 可以按项目配置允许；M1 用显式清单，M2 换成审批。"""
    ctx = replace(
        make_policy_context(tmp_path),
        declared_risk=Risk.MEDIUM,
        declared_side_effect=SideEffect.LOCAL_WRITE,
    )

    result = await CONFIGURED.evaluate(make_tool_call("run_command"), ctx)

    assert result.decision is PolicyDecision.ALLOW
    assert result.reason_code is PolicyReason.CONFIGURED_MEDIUM_ALLOWED


async def test_configured_allowlist_does_not_apply_to_other_tools(tmp_path: Path) -> None:
    ctx = replace(
        make_policy_context(tmp_path),
        declared_risk=Risk.MEDIUM,
        declared_side_effect=SideEffect.LOCAL_WRITE,
    )

    result = await CONFIGURED.evaluate(make_tool_call("write_file"), ctx)

    assert result.decision is PolicyDecision.REQUIRE_APPROVAL


async def test_configured_allowlist_never_unlocks_high_risk(tmp_path: Path) -> None:
    ctx = replace(
        make_policy_context(tmp_path),
        declared_risk=Risk.HIGH,
        declared_side_effect=SideEffect.LOCAL_WRITE,
    )

    result = await CONFIGURED.evaluate(make_tool_call("run_command"), ctx)

    assert result.decision is PolicyDecision.DENY
