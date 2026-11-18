"""审批的领域类型（ADR-0006）。

三个对象的分工：

- `ApprovalRequest`：给人看的一次请示。只带**有界预览**与摘要，不带原始参数映射，
  避免原始参数顺手流进审计日志。
- `Approval`：一次具体授权，绑定 `call_id + args_digest`；参数变了就失效。
- `ApprovalDecision`：审批人的回答，只有"批准"和"拒绝"两种——超时由循环转成拒绝。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from reliable_agent.domain.digest import is_sha256_hex
from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.domain.risk import Risk, SideEffect

# 预览上限：够看清"要做什么"，又不至于把大文件内容贴进终端。
MAX_PREVIEW_CHARS = 500


class ApprovalDecision(StrEnum):
    """审批结果。超时不是第三种结果，由循环映射为 `DENIED`（ADR-0006 §5）。"""

    APPROVED = "approved"
    DENIED = "denied"


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    """一次待审批调用的描述。

    `preview` 是给人看的参数摘要（调用方负责截断与脱敏）；审批事件不记录它，
    只记录 `args_digest` 的前缀。
    """

    approval_id: str
    conversation_id: str
    run_id: str
    tool_call_id: str
    tool_name: str
    args_digest: str
    risk: Risk
    side_effect: SideEffect
    preview: str
    scope: str = "once"
    timeout_seconds: float | None = None

    def __post_init__(self) -> None:
        for name in (
            "approval_id",
            "conversation_id",
            "run_id",
            "tool_call_id",
            "tool_name",
            "scope",
        ):
            if not getattr(self, name):
                raise DomainValidationError(f"{name} 不能为空")
        if not is_sha256_hex(self.args_digest):
            raise DomainValidationError("args_digest 必须是 sha256 十六进制摘要")
        if not isinstance(self.risk, Risk):
            raise DomainValidationError(f"risk 必须是 Risk，收到 {self.risk!r}")
        if not isinstance(self.side_effect, SideEffect):
            raise DomainValidationError("side_effect 必须是 SideEffect")
        if not isinstance(self.preview, str) or not self.preview:
            raise DomainValidationError("preview 不能为空")
        if len(self.preview) > MAX_PREVIEW_CHARS:
            raise DomainValidationError(f"preview 超过 {MAX_PREVIEW_CHARS} 字符，请在调用方截断")
        if self.timeout_seconds is not None and self.timeout_seconds <= 0:
            raise DomainValidationError("timeout_seconds 必须大于 0")

    @property
    def digest_prefix(self) -> str:
        """审计事件里用它指代参数，而不是记录原文。"""
        return self.args_digest[:12]

    @property
    def is_dangerous(self) -> bool:
        """High / Critical 在策略层就该被拒，不应走到审批（ADR-0006 §6）。"""
        return self.risk in (Risk.HIGH, Risk.CRITICAL)


@dataclass(frozen=True, slots=True)
class Approval:
    """一次人工批准。绑定 run + call + 参数摘要 + 作用域（规范 §6.6）。"""

    approval_id: str
    run_id: str
    tool_call_id: str
    args_digest: str
    scope: str
    granted_at: str

    def __post_init__(self) -> None:
        for name in ("approval_id", "run_id", "tool_call_id", "scope", "granted_at"):
            if not getattr(self, name):
                raise DomainValidationError(f"{name} 不能为空")
        if not is_sha256_hex(self.args_digest):
            raise DomainValidationError("args_digest 必须是 sha256 十六进制摘要")
