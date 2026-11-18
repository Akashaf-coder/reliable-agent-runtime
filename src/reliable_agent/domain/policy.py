"""策略决策的领域类型（规范 §6.6）。

Policy 只做决策，不执行工具。M1 只实现"低风险且无副作用才放行"的静态策略，
审批通道属于 M2；但类型契约先定下来，免得 M2 改接口。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from reliable_agent.domain.errors import DomainValidationError


class PolicyDecision(StrEnum):
    """三态决策，与规范 §6.6 一致。"""

    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


class PolicyReason(StrEnum):
    """M1 已定义的决策原因码；新增需同步审计事件与测试。"""

    LOW_RISK_AUTO_ALLOWED = "low_risk_auto_allowed"
    CONFIGURED_MEDIUM_ALLOWED = "configured_medium_allowed"
    APPROVAL_GRANTED = "approval_granted"
    RISK_REQUIRES_APPROVAL = "risk_requires_approval"
    RISK_DENIED = "risk_denied"
    SIDE_EFFECT_DENIED = "side_effect_denied"


@dataclass(frozen=True, slots=True)
class PolicyResult:
    """一次策略决策。

    `reason_code` 进审计事件，`user_message` 面向用户与模型（给模型的错误信息必须能指导
    下一步，因此不能是空串，也不能泄露内部路径以外的敏感信息）。
    """

    decision: PolicyDecision
    reason_code: PolicyReason
    user_message: str
    constraints: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.decision, PolicyDecision):
            raise DomainValidationError(f"decision 必须是 PolicyDecision，收到 {self.decision!r}")
        if not isinstance(self.reason_code, PolicyReason):
            raise DomainValidationError("reason_code 必须是 PolicyReason")
        if not self.user_message:
            raise DomainValidationError("user_message 不能为空")
        object.__setattr__(self, "constraints", MappingProxyType(dict(self.constraints)))

    @property
    def allowed(self) -> bool:
        return self.decision is PolicyDecision.ALLOW
