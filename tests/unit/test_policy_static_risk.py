"""策略：静态风险分层 + 授权放行 + 硬拒绝不可覆盖（ADR-0006 §6）。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from reliable_agent.application.policy import StaticRiskPolicy
from reliable_agent.domain.context import PolicyContext
from reliable_agent.domain.policy import PolicyDecision, PolicyReason, PolicyResult
from reliable_agent.domain.risk import Risk, SideEffect
from tests.factories import make_approval, make_policy_context, make_tool_call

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


# ---- 授权（ADR-0006 §3） ---------------------------------------------------


def _granted_ctx(
    tmp_path: Path, *, call_id: str = "call_test", args: dict[str, object] | None = None
) -> PolicyContext:
    base = make_policy_context(tmp_path)
    return replace(
        base,
        declared_risk=Risk.MEDIUM,
        declared_side_effect=SideEffect.LOCAL_WRITE,
        grants=(make_approval(tool_call_id=call_id, args=args or {"path": "a.py"}),),
    )


async def test_matching_grant_allows_medium(tmp_path: Path) -> None:
    result = await POLICY.evaluate(
        make_tool_call("run_command", call_id="call_test"),
        _granted_ctx(tmp_path, call_id="call_test"),
    )

    assert result.decision is PolicyDecision.ALLOW
    assert result.reason_code is PolicyReason.APPROVAL_GRANTED


async def test_grant_for_another_call_does_not_apply(tmp_path: Path) -> None:
    result = await POLICY.evaluate(
        make_tool_call("run_command", call_id="call_test"),
        _granted_ctx(tmp_path, call_id="call_other"),
    )

    assert result.decision is PolicyDecision.REQUIRE_APPROVAL
    assert result.reason_code is PolicyReason.RISK_REQUIRES_APPROVAL


async def test_grant_is_invalidated_when_arguments_change(tmp_path: Path) -> None:
    # 上下文里的参数摘要来自 make_policy_context 的 {"path": "a.py"}，
    # 而授权绑定的是 {"path": "b.py"}，摘要不同 → 旧批准失效。
    result = await POLICY.evaluate(
        make_tool_call("run_command", call_id="call_test"),
        _granted_ctx(tmp_path, call_id="call_test", args={"path": "b.py"}),
    )

    assert result.decision is PolicyDecision.REQUIRE_APPROVAL


async def test_grant_from_another_run_does_not_apply(tmp_path: Path) -> None:
    ctx = _granted_ctx(tmp_path, call_id="call_test")
    ctx = replace(ctx, grants=tuple(replace(g, run_id="other_run") for g in ctx.grants))

    result = await POLICY.evaluate(make_tool_call("run_command", call_id="call_test"), ctx)

    assert result.decision is PolicyDecision.REQUIRE_APPROVAL


@pytest.mark.parametrize(
    ("risk", "side_effect"),
    [
        (Risk.HIGH, SideEffect.NONE),
        (Risk.CRITICAL, SideEffect.NONE),
        (Risk.MEDIUM, SideEffect.EXTERNAL_WRITE),
    ],
)
async def test_grant_cannot_override_hard_denies(
    tmp_path: Path, risk: Risk, side_effect: SideEffect
) -> None:
    """用户点了「同意」也越不过硬边界（ADR-0006 §6）。"""
    ctx = replace(_granted_ctx(tmp_path), declared_risk=risk, declared_side_effect=side_effect)

    result = await POLICY.evaluate(make_tool_call("run_command", call_id="call_test"), ctx)

    assert result.decision is PolicyDecision.DENY


async def test_preapproval_cannot_override_hard_denies(tmp_path: Path) -> None:
    """配置白名单同样越不过硬边界。"""
    policy = StaticRiskPolicy(allowed_medium_tools=["run_command"])
    ctx = replace(
        make_policy_context(tmp_path), declared_risk=Risk.HIGH, declared_side_effect=SideEffect.NONE
    )

    result = await policy.evaluate(make_tool_call("run_command", call_id="call_test"), ctx)

    assert result.decision is PolicyDecision.DENY
    assert result.reason_code is PolicyReason.RISK_DENIED


async def test_grant_takes_precedence_over_preapproval(tmp_path: Path) -> None:
    """两者都允许时，原因码应指向更具体的授权，便于审计。"""
    policy = StaticRiskPolicy(allowed_medium_tools=["run_command"])

    result = await policy.evaluate(
        make_tool_call("run_command", call_id="call_test"), _granted_ctx(tmp_path)
    )

    assert result.reason_code is PolicyReason.APPROVAL_GRANTED


async def test_low_risk_with_local_write_also_requires_grant(tmp_path: Path) -> None:
    ctx = replace(
        _granted_ctx(tmp_path), declared_risk=Risk.LOW, declared_side_effect=SideEffect.LOCAL_WRITE
    )

    result = await POLICY.evaluate(make_tool_call("run_command", call_id="call_test"), ctx)

    assert result.decision is PolicyDecision.ALLOW
    assert result.reason_code is PolicyReason.APPROVAL_GRANTED
