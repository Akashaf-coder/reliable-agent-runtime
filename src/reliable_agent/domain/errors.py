"""领域层错误分类与错误值对象。

错误码与工程规范 §7.3 的表格一一对应；新增错误码必须同步规范并走 ADR。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Final


class ErrorCode(StrEnum):
    """标准错误分类（规范 §7.3）。"""

    INVALID_ARGUMENTS = "invalid_arguments"
    TOOL_NOT_FOUND = "tool_not_found"
    PERMISSION_DENIED = "permission_denied"
    APPROVAL_REQUIRED = "approval_required"
    PATH_OUT_OF_SCOPE = "path_out_of_scope"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    RATE_LIMITED = "rate_limited"
    TRANSIENT_FAILURE = "transient_failure"
    EXECUTION_FAILED = "execution_failed"
    OUTPUT_TOO_LARGE = "output_too_large"
    INTERNAL_ERROR = "internal_error"


_RETRYABLE_BY_DEFAULT: Final[Mapping[ErrorCode, bool]] = MappingProxyType(
    {
        ErrorCode.INVALID_ARGUMENTS: False,
        ErrorCode.TOOL_NOT_FOUND: False,
        ErrorCode.PERMISSION_DENIED: False,
        ErrorCode.APPROVAL_REQUIRED: False,
        ErrorCode.PATH_OUT_OF_SCOPE: False,
        ErrorCode.TIMEOUT: False,
        ErrorCode.CANCELLED: False,
        ErrorCode.RATE_LIMITED: True,
        ErrorCode.TRANSIENT_FAILURE: True,
        ErrorCode.EXECUTION_FAILED: False,
        ErrorCode.OUTPUT_TOO_LARGE: False,
        ErrorCode.INTERNAL_ERROR: False,
    }
)


def default_retryable(code: ErrorCode) -> bool:
    """返回该错误码的默认可重试性（规范 §7.3 "默认可重试"列）。

    注意：`timeout` 在规范中标注为"视工具而定"，此处保守地默认不可重试，
    由具体工具显式声明 `retryable=True` 才允许自动重试（规范 §7.4）。
    """
    return _RETRYABLE_BY_DEFAULT[code]


class DomainError(Exception):
    """领域层可预期错误的基类。"""


class DomainValidationError(DomainError, ValueError):
    """构造期校验失败。同时继承 ValueError，调用方可按惯例捕获。"""


class ContextBudgetExceeded(DomainError):
    """上下文压缩后仍超出可用输入预算（ADR-0007 §3 的显式失败路径）。"""

    def __init__(self, estimated_tokens: int, available_tokens: int) -> None:
        self.estimated_tokens = estimated_tokens
        self.available_tokens = available_tokens
        super().__init__(
            f"上下文超出预算：估算 {estimated_tokens} tokens > 可用 {available_tokens} tokens"
        )


class ProjectInstructionsError(DomainError):
    """项目指令（AGENTS.md）无法安全加载：不是普通文件、越界、过大或非 UTF-8。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)


class ArtifactNotFoundError(DomainError):
    """引用的 artifact 不存在（引用格式合法，但存储里没有内容）。"""

    def __init__(self, ref: str) -> None:
        self.ref = ref
        super().__init__(f"artifact 不存在: {ref}")


class PersistenceError(DomainError):
    """持久化层可预期错误的基类（ADR-0008 §3）。"""


class VersionConflict(PersistenceError):
    """乐观版本与数据库当前版本不一致：commit 拒绝覆盖。"""

    def __init__(self, conversation_id: str, expected_version: int, actual_version: int) -> None:
        self.conversation_id = conversation_id
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"版本冲突: conversation={conversation_id!r} "
            f"expected={expected_version} actual={actual_version}"
        )


class SchemaVersionError(PersistenceError):
    """数据库 schema 版本高于当前代码支持的版本：拒绝加载。"""

    def __init__(self, found: int, supported: int) -> None:
        self.found = found
        self.supported = supported
        super().__init__(f"数据库 schema 版本 {found} 高于支持的版本 {supported}，拒绝加载")


class PersistentStateError(PersistenceError):
    """持久化状态不允许本次操作（例如对已终态 claim 再次 complete）。"""


class SkillError(DomainError):
    """Skills 无法安全加载：格式非法、非 UTF-8、越界、符号链接或超限。"""


class ManualInterventionRequired(DomainError):
    """恢复时发现结果未知的副作用调用：不自动重放，转人工处理（ADR-0008 §5）。"""

    def __init__(self, conversation_id: str, call_ids: Sequence[str]) -> None:
        self.conversation_id = conversation_id
        self.call_ids = tuple(call_ids)
        joined = ", ".join(self.call_ids) if self.call_ids else "?"
        super().__init__(
            f"会话 {conversation_id!r} 存在结果未知的副作用调用（{joined}），"
            "需要人工确认，已停止恢复且不会自动重放"
        )


class ProviderError(DomainError):
    """模型供应商调用失败。

    重试性由 `retryable` 显式给出，而不是从错误码推断——模型请求在 ADR-0003 §6 被视为
    幂等，因此 `timeout` 在这里可以是可重试的，与工具侧的保守默认不同。
    """

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        retryable: bool,
        retry_after_seconds: float | None = None,
    ) -> None:
        if not isinstance(code, ErrorCode):
            raise DomainValidationError(f"code 必须是 ErrorCode，收到 {code!r}")
        if not message:
            raise DomainValidationError("message 不能为空")
        if retry_after_seconds is not None and retry_after_seconds <= 0:
            raise DomainValidationError("retry_after_seconds 必须大于 0")
        self.code = code
        self.message = message
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"{code.value}: {message}")


@dataclass(frozen=True, slots=True)
class ToolError:
    """可序列化的工具错误描述。

    `details` 只允许放诊断用的结构化数据，不得包含调用栈、密钥或无界输出。
    """

    code: ErrorCode
    message: str
    retryable: bool
    details: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.code, ErrorCode):
            raise DomainValidationError(f"code 必须是 ErrorCode，收到 {self.code!r}")
        if not self.message:
            raise DomainValidationError("message 不能为空")
        if not isinstance(self.retryable, bool):
            raise DomainValidationError("retryable 必须是 bool")
        object.__setattr__(self, "details", MappingProxyType(dict(self.details)))

    @classmethod
    def of(
        cls,
        code: ErrorCode,
        message: str,
        *,
        retryable: bool | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> ToolError:
        """按错误码创建，默认重试性取自规范表格。"""
        return cls(
            code=code,
            message=message,
            retryable=default_retryable(code) if retryable is None else retryable,
            details=dict(details or {}),
        )
