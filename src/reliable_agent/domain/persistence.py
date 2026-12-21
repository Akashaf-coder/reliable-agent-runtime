"""持久化协议与结果类型（M4-T1，ADR-0008 §3）。

`Persistence` 是 M4 的写入边界：状态、消息、事件、工具调用 claim 与审批记录
都经由它落库。所有改变状态的方法都显式接收 `holder`，实现必须在**同一事务**内
校验会话租约与乐观版本（fencing），不匹配即拒写。

M1–M3 默认不注入 Persistence；`persistence=None` 时运行与之前完全一致。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable

from reliable_agent.domain.approval import Approval
from reliable_agent.domain.context import ToolCallRecord
from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.domain.events import RuntimeEvent
from reliable_agent.domain.state import ConversationState, ToolCallState
from reliable_agent.domain.tools import ToolResult


class ClaimOutcome(StrEnum):
    """`claim_tool_call` 的结果（ADR-0008 §3 的状态表）。"""

    CLAIMED = "claimed"
    ALREADY_CLAIMED = "already_claimed"
    ALREADY_SUCCEEDED = "already_succeeded"
    ALREADY_FAILED = "already_failed"
    UNKNOWN_OUTCOME = "unknown_outcome"


_ALLOWED_RECORD_STATES: dict[ClaimOutcome, frozenset[ToolCallState]] = {
    ClaimOutcome.CLAIMED: frozenset({ToolCallState.CLAIMED}),
    ClaimOutcome.ALREADY_CLAIMED: frozenset({ToolCallState.CLAIMED, ToolCallState.RUNNING}),
    ClaimOutcome.ALREADY_SUCCEEDED: frozenset({ToolCallState.SUCCEEDED}),
    ClaimOutcome.ALREADY_FAILED: frozenset({ToolCallState.FAILED, ToolCallState.CANCELLED}),
    ClaimOutcome.UNKNOWN_OUTCOME: frozenset({ToolCallState.UNKNOWN_OUTCOME}),
}

_OUTCOMES_REQUIRING_RESULT: frozenset[ClaimOutcome] = frozenset(
    {
        ClaimOutcome.ALREADY_SUCCEEDED,
        ClaimOutcome.ALREADY_FAILED,
        ClaimOutcome.UNKNOWN_OUTCOME,
    }
)


@dataclass(frozen=True, slots=True)
class ClaimResult:
    """一次 claim 的结果；调用方只允许在 `outcome == CLAIMED` 时执行工具。"""

    outcome: ClaimOutcome
    record: ToolCallRecord
    result: ToolResult | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.outcome, ClaimOutcome):
            raise DomainValidationError(f"outcome 必须是 ClaimOutcome，收到 {self.outcome!r}")
        if not isinstance(self.record, ToolCallRecord):
            raise DomainValidationError("record 必须是 ToolCallRecord")
        if self.record.state not in _ALLOWED_RECORD_STATES[self.outcome]:
            raise DomainValidationError(
                f"outcome={self.outcome} 与 record.state={self.record.state} 不一致"
            )
        if self.outcome in _OUTCOMES_REQUIRING_RESULT:
            if self.result is None:
                raise DomainValidationError(f"outcome={self.outcome} 必须携带既有结果")
        elif self.result is not None:
            raise DomainValidationError(f"outcome={self.outcome} 不应携带工具结果")
        if self.result is not None:
            if not isinstance(self.result, ToolResult):
                raise DomainValidationError("result 必须是 ToolResult")
            if self.result.call_id != self.record.call_id:
                raise DomainValidationError("result.call_id 与 record.call_id 不一致")


@runtime_checkable
class Persistence(Protocol):
    """SQLite（或测试内存实现）的持久化契约（ADR-0008 §3，协议 v0.5）。

    实现方必须遵守：

    - `commit` / `claim_tool_call` / `complete_tool_call` / `reclaim_tool_call`
      在同一事务内校验 holder 与租约有效期、校验乐观版本；不匹配抛
      `LeaseLostError` / `VersionConflict` 且不写入；
    - `commit` 返回新版本号（expected_version + 1），调用方写回 `state.version`；
    - 工具调用 claim 唯一：第二次 claim 返回既有结果，不能再次执行。
    """

    async def load(self, conversation_id: str) -> ConversationState | None: ...

    async def commit(
        self,
        state: ConversationState,
        expected_version: int,
        events: Sequence[RuntimeEvent],
        *,
        holder: str,
    ) -> int: ...

    async def append_events(self, events: Sequence[RuntimeEvent]) -> None: ...

    async def lookup_claim(self, call_id: str) -> ClaimResult | None: ...

    async def claim_tool_call(self, record: ToolCallRecord, *, holder: str) -> ClaimResult: ...

    async def complete_tool_call(
        self, call_id: str, result: ToolResult, *, holder: str
    ) -> None: ...

    async def reclaim_tool_call(self, call_id: str, *, holder: str) -> ToolCallRecord: ...

    async def record_approval(self, approval: Approval, *, holder: str) -> None: ...

    async def list_approvals(self, run_id: str) -> Sequence[Approval]: ...

    async def acquire_lease(
        self, conversation_id: str, holder: str, *, ttl_seconds: float = 300.0
    ) -> None: ...

    async def renew_lease(
        self, conversation_id: str, holder: str, *, ttl_seconds: float = 300.0
    ) -> None: ...

    async def release_lease(self, conversation_id: str, holder: str) -> None: ...

    async def lease_holder(self, conversation_id: str) -> str | None: ...
