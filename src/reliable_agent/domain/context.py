"""工具与策略执行所需的上下文对象（ADR-0001 §4）。

这些对象由 AgentLoop 构造并注入，工具与策略不得自行创建，也不得读取任何全局状态。
字段只增不减：新增字段需先写 ADR。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

# 显式重导出：Approval 的定义在 approval.py，但上下文模块一直是它的公开入口。
from reliable_agent.domain.approval import Approval as Approval
from reliable_agent.domain.digest import is_sha256_hex
from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.domain.protocols import ArtifactStore, EventSink
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.state import ToolCallState


class CancelToken:
    """取消信号。只暴露"取消/查询/等待"，避免工具擅自触发他人的取消。"""

    __slots__ = ("_event",)

    def __init__(self) -> None:
        self._event = asyncio.Event()

    def set(self) -> None:
        self._event.set()

    def is_set(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()

    def raise_if_set(self) -> None:
        if self._event.is_set():
            raise asyncio.CancelledError("运行已取消")


@dataclass(frozen=True, slots=True)
class ToolRuntimeConfig:
    """工具运行的冻结配置快照，保证一次调用内行为不随外部配置漂移。"""

    default_timeout_seconds: float = 30.0
    max_output_bytes: int = 200_000
    # 仅对 side_effect=none 的工具生效；有副作用的调用重试必须带幂等键（M4 之后）。
    max_retries: int = 1
    retry_backoff_seconds: float = 0.1

    def __post_init__(self) -> None:
        if self.default_timeout_seconds <= 0:
            raise DomainValidationError("default_timeout_seconds 必须大于 0")
        if self.max_output_bytes <= 0:
            raise DomainValidationError("max_output_bytes 必须大于 0")
        if self.max_retries < 0:
            raise DomainValidationError("max_retries 不能为负")
        if self.retry_backoff_seconds < 0:
            raise DomainValidationError("retry_backoff_seconds 不能为负")


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    """工具调用的持久化记录（M4 落库；M1–M2 仅存在于内存）。"""

    call_id: str
    run_id: str
    tool_name: str
    args_digest: str
    state: ToolCallState
    created_at: str
    updated_at: str
    attempts: int = 0

    def __post_init__(self) -> None:
        for name in ("call_id", "run_id", "tool_name", "created_at", "updated_at"):
            if not getattr(self, name):
                raise DomainValidationError(f"{name} 不能为空")
        if not isinstance(self.state, ToolCallState):
            raise DomainValidationError(f"state 必须是 ToolCallState，收到 {self.state!r}")
        if not is_sha256_hex(self.args_digest):
            raise DomainValidationError("args_digest 必须是 sha256 十六进制摘要")
        if self.attempts < 0:
            raise DomainValidationError("attempts 不能为负")


@dataclass(frozen=True, slots=True)
class ToolContext:
    """工具执行上下文（ADR-0001 §4 定稿字段）。"""

    run_id: str
    conversation_id: str
    step: int
    tool_call_id: str
    workspace_root: Path
    read_roots: tuple[Path, ...]
    write_roots: tuple[Path, ...]
    cancel_token: CancelToken
    config: ToolRuntimeConfig
    deadline_at: datetime | None = None
    event_sink: EventSink | None = None
    artifact_store: ArtifactStore | None = None
    # 本次运行已获得的授权；注册表把它透传进 PolicyContext（ADR-0006 §3）。
    approvals: tuple[Approval, ...] = ()

    def __post_init__(self) -> None:
        for name in ("run_id", "conversation_id", "tool_call_id"):
            if not getattr(self, name):
                raise DomainValidationError(f"{name} 不能为空")
        if self.step < 0:
            raise DomainValidationError("step 不能为负")
        if not self.workspace_root.is_absolute():
            raise DomainValidationError("workspace_root 必须是绝对路径")
        for root in (*self.read_roots, *self.write_roots):
            if not root.is_absolute():
                raise DomainValidationError("读写根必须是绝对路径")
        if self.deadline_at is not None and self.deadline_at.tzinfo is None:
            raise DomainValidationError("deadline_at 必须带时区")
        for approval in self.approvals:
            if not isinstance(approval, Approval):
                raise DomainValidationError("approvals 只能包含 Approval")

    def remaining_seconds(self, now: datetime) -> float | None:
        """返回剩余预算秒数；未设 deadline 时返回 None。"""
        if self.deadline_at is None:
            return None
        return (self.deadline_at - now).total_seconds()


@dataclass(frozen=True, slots=True)
class PolicyContext:
    """策略决策上下文（ADR-0001 §4 定稿字段）。"""

    run_id: str
    step: int
    workspace_root: Path
    declared_risk: Risk
    declared_side_effect: SideEffect
    normalized_args: Mapping[str, Any]
    args_digest: str
    sandbox_available: bool
    grants: Sequence[Approval] = field(default_factory=tuple)
    prior_calls: Sequence[ToolCallRecord] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.run_id:
            raise DomainValidationError("run_id 不能为空")
        if self.step < 0:
            raise DomainValidationError("step 不能为负")
        if not isinstance(self.declared_risk, Risk):
            raise DomainValidationError("declared_risk 必须是 Risk")
        if not isinstance(self.declared_side_effect, SideEffect):
            raise DomainValidationError("declared_side_effect 必须是 SideEffect")
        if not is_sha256_hex(self.args_digest):
            raise DomainValidationError("args_digest 必须是 sha256 十六进制摘要")
        object.__setattr__(self, "normalized_args", MappingProxyType(dict(self.normalized_args)))
        object.__setattr__(self, "grants", tuple(self.grants))
        object.__setattr__(self, "prior_calls", tuple(self.prior_calls))

    def has_grant_for(self, tool_call_id: str) -> bool:
        """是否已有绑定到"同一 run + 同一调用 + 同一参数摘要"的批准。

        三个条件缺一不可（ADR-0006 §3）：跨 run 的授权、改了参数的调用、
        或者只是同名工具，都不能复用旧批准。
        """
        return any(
            grant.run_id == self.run_id
            and grant.tool_call_id == tool_call_id
            and grant.args_digest == self.args_digest
            for grant in self.grants
        )
