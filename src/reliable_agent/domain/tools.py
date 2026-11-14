"""工具契约与工具结果（规范 §6.3、§7.2）。

`ToolResult` 的不变量：
- `success` 当且仅当 `error is None`；
- `unknown_outcome` 允许 `error is None`，因为它由恢复流程写入而非工具返回；
- 其余状态必须携带 `ToolError`，否则调用方无法区分失败原因。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

from reliable_agent.domain.context import ToolContext
from reliable_agent.domain.errors import DomainError, DomainValidationError, ToolError
from reliable_agent.domain.risk import Risk, SideEffect


class ToolResultStatus(StrEnum):
    """工具结果状态（规范 §7.2 + ADR-0002 的 `unknown_outcome`）。"""

    SUCCESS = "success"
    ERROR = "error"
    DENIED = "denied"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    UNKNOWN_OUTCOME = "unknown_outcome"


_STATUSES_REQUIRING_ERROR: frozenset[ToolResultStatus] = frozenset(
    {
        ToolResultStatus.ERROR,
        ToolResultStatus.DENIED,
        ToolResultStatus.CANCELLED,
        ToolResultStatus.TIMEOUT,
    }
)


@dataclass(frozen=True, slots=True)
class ToolResult:
    """可序列化的工具结果。"""

    call_id: str
    status: ToolResultStatus
    output: Any | None = None
    error: ToolError | None = None
    truncated: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.call_id:
            raise DomainValidationError("call_id 不能为空")
        if not isinstance(self.status, ToolResultStatus):
            raise DomainValidationError(f"status 必须是 ToolResultStatus，收到 {self.status!r}")
        if self.status is ToolResultStatus.SUCCESS and self.error is not None:
            raise DomainValidationError("success 结果不得携带 error")
        if self.status in _STATUSES_REQUIRING_ERROR and self.error is None:
            raise DomainValidationError(f"{self.status} 结果必须携带 error")
        if not isinstance(self.truncated, bool):
            raise DomainValidationError("truncated 必须是 bool")
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

    @classmethod
    def success(
        cls,
        call_id: str,
        output: Any | None = None,
        *,
        truncated: bool = False,
        metadata: Mapping[str, Any] | None = None,
    ) -> ToolResult:
        return cls(
            call_id=call_id,
            status=ToolResultStatus.SUCCESS,
            output=output,
            truncated=truncated,
            metadata=dict(metadata or {}),
        )

    @classmethod
    def failure(
        cls,
        call_id: str,
        error: ToolError,
        *,
        status: ToolResultStatus = ToolResultStatus.ERROR,
        metadata: Mapping[str, Any] | None = None,
    ) -> ToolResult:
        return cls(call_id=call_id, status=status, error=error, metadata=dict(metadata or {}))


class ToolFailure(DomainError):
    """工具主动放弃本次调用并给出结构化原因（如路径越界）。

    工具实现抛它表示"这是预期内的失败"，由执行层转成 `ToolResult`；未捕获的其它异常
    会被映射成 `internal_error`，两者在追踪上必须可区分。
    """

    def __init__(self, error: ToolError) -> None:
        self.error = error
        super().__init__(f"{error.code.value}: {error.message}")


@runtime_checkable
class Tool(Protocol):
    """工具定义（规范 §6.3、§7.1）。

    描述必须说明适用范围、参数、输出与副作用，不能依赖隐藏 prompt 修复歧义。
    """

    name: str
    description: str
    input_schema: Mapping[str, Any]
    risk: Risk
    side_effect: SideEffect

    async def execute(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult: ...
