"""M1 静态策略：默认最小权限（规范 §8.1）。

规则刻意写得**笨**：不看参数内容，只看工具声明的风险与副作用分类。

- HIGH / CRITICAL → 拒绝；
- 外部写 → 拒绝（M1 没有任何外部写工具，出现即说明声明错了）；
- MEDIUM 或带本地副作用 → 要求审批（M1 没有审批通道，因此实际结果是 fail-closed）；
- LOW 且无副作用 → 自动允许。

M2 会用"工具类型 + 参数 + 作用域"的动态判定替换本实现，但 `Policy` 协议不变。
"""

from __future__ import annotations

from reliable_agent.domain.context import PolicyContext
from reliable_agent.domain.messages import ToolCall
from reliable_agent.domain.policy import PolicyDecision, PolicyReason, PolicyResult
from reliable_agent.domain.risk import Risk, SideEffect


class StaticRiskPolicy:
    """按静态声明分层的 M1 策略。"""

    async def evaluate(self, call: ToolCall, ctx: PolicyContext) -> PolicyResult:
        risk = ctx.declared_risk
        side_effect = ctx.declared_side_effect

        if risk in (Risk.HIGH, Risk.CRITICAL):
            return PolicyResult(
                PolicyDecision.DENY,
                PolicyReason.RISK_DENIED,
                f"工具 {call.name} 被声明为 {risk.value} 风险，M1 默认拒绝",
                constraints={"tool": call.name, "risk": risk.value},
            )

        if side_effect is SideEffect.EXTERNAL_WRITE:
            return PolicyResult(
                PolicyDecision.DENY,
                PolicyReason.SIDE_EFFECT_DENIED,
                f"工具 {call.name} 会写外部系统，M1 不提供此类能力",
                constraints={"tool": call.name, "side_effect": side_effect.value},
            )

        if risk is Risk.MEDIUM or side_effect is SideEffect.LOCAL_WRITE:
            return PolicyResult(
                PolicyDecision.REQUIRE_APPROVAL,
                PolicyReason.RISK_REQUIRES_APPROVAL,
                f"工具 {call.name} 需要人工批准；M1 尚未提供审批通道（M2 交付）",
                constraints={"tool": call.name, "risk": risk.value},
            )

        return PolicyResult(
            PolicyDecision.ALLOW,
            PolicyReason.LOW_RISK_AUTO_ALLOWED,
            f"工具 {call.name} 为低风险只读操作",
            constraints={"tool": call.name},
        )
