"""策略：静态风险分层 + 真实审批（规范 §6.6、§8.1；ADR-0006 §6）。

判定顺序是**固定的**，不允许调换：

```text
1. HIGH / CRITICAL     → deny        （授权也不能覆盖）
2. external_write      → deny        （授权也不能覆盖）
3. MEDIUM 或 local_write
    3a. 有匹配授权      → allow
    3b. 在配置白名单里   → allow       （操作者级预批准）
    3c. 其余            → require_approval
4. LOW 且无副作用       → allow
```

第 1、2 条排在授权检查之前，是这一层最重要的性质：**用户点了「同意」也越不过硬边界**。
"""

from __future__ import annotations

from collections.abc import Sequence

from reliable_agent.domain.context import PolicyContext
from reliable_agent.domain.messages import ToolCall
from reliable_agent.domain.policy import PolicyDecision, PolicyReason, PolicyResult
from reliable_agent.domain.risk import Risk, SideEffect


class StaticRiskPolicy:
    """M2 的策略实现。

    `allowed_medium_tools` 是操作者级预批准：列在这里的中风险工具无需逐次确认。
    它与人工授权的区别是「谁在什么粒度上做的决定」——预批准对工具持续有效，
    人工授权只对一次调用且绑定参数摘要（ADR-0006 §3）。两者都不能突破硬拒绝。
    """

    def __init__(self, *, allowed_medium_tools: Sequence[str] = ()) -> None:
        self._allowed_medium = frozenset(allowed_medium_tools)

    async def evaluate(self, call: ToolCall, ctx: PolicyContext) -> PolicyResult:
        risk = ctx.declared_risk
        side_effect = ctx.declared_side_effect

        # 1. 硬拒绝：高风险与关键风险，任何授权都不覆盖。
        if risk in (Risk.HIGH, Risk.CRITICAL):
            return PolicyResult(
                PolicyDecision.DENY,
                PolicyReason.RISK_DENIED,
                f"工具 {call.name} 被声明为 {risk.value} 风险，审批不能覆盖此类操作",
                constraints={"tool": call.name, "risk": risk.value},
            )

        # 2. 硬拒绝：外部写。
        if side_effect is SideEffect.EXTERNAL_WRITE:
            return PolicyResult(
                PolicyDecision.DENY,
                PolicyReason.SIDE_EFFECT_DENIED,
                f"工具 {call.name} 会写外部系统，M2 不提供此类能力",
                constraints={"tool": call.name, "side_effect": side_effect.value},
            )

        # 3. 中风险或带本地副作用：授权 → 预批准 → 逐次审批。
        if risk is Risk.MEDIUM or side_effect is SideEffect.LOCAL_WRITE:
            if ctx.has_grant_for(call.id):
                return PolicyResult(
                    PolicyDecision.ALLOW,
                    PolicyReason.APPROVAL_GRANTED,
                    f"工具 {call.name} 已获人工批准（绑定本次调用与参数摘要）",
                    constraints={"tool": call.name, "risk": risk.value},
                )
            if call.name in self._allowed_medium:
                return PolicyResult(
                    PolicyDecision.ALLOW,
                    PolicyReason.CONFIGURED_MEDIUM_ALLOWED,
                    f"工具 {call.name} 由项目配置预批准（无需逐次确认）",
                    constraints={"tool": call.name, "risk": risk.value},
                )
            return PolicyResult(
                PolicyDecision.REQUIRE_APPROVAL,
                PolicyReason.RISK_REQUIRES_APPROVAL,
                f"工具 {call.name} 需要人工批准",
                constraints={"tool": call.name, "risk": risk.value},
            )

        # 4. 低风险且无副作用。
        return PolicyResult(
            PolicyDecision.ALLOW,
            PolicyReason.LOW_RISK_AUTO_ALLOWED,
            f"工具 {call.name} 为低风险只读操作",
            constraints={"tool": call.name},
        )
