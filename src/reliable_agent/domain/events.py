"""运行事件（规范 §6.8、§7）。

事件是可重放的观察记录，不是状态本身；写入者只追加，不得修改既有事件。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from reliable_agent.domain.errors import DomainValidationError, ErrorCode
from reliable_agent.domain.ids import parse_iso


class EventType(StrEnum):
    """M1 需要的最小事件集合；新增事件类型需与 tracing 契约同步。"""

    RUN_STARTED = "run.started"
    RUN_RESUMED = "run.resumed"
    RUN_COMPLETED = "run.completed"
    RUN_LIMIT_REACHED = "run.limit_reached"
    RUN_FAILED = "run.failed"
    RUN_CANCELLED = "run.cancelled"
    STEP_STARTED = "step.started"
    MODEL_REQUESTED = "model.requested"
    MODEL_RESPONDED = "model.responded"
    TOOL_PROPOSED = "tool.proposed"
    TOOL_APPROVAL_REQUESTED = "tool.approval_requested"
    TOOL_APPROVED = "tool.approved"
    TOOL_DENIED = "tool.denied"
    TOOL_CLAIMED = "tool.claimed"
    TOOL_COMPLETED = "tool.completed"
    TOOL_UNKNOWN_OUTCOME = "tool.unknown_outcome"
    CONTEXT_COMPACTED = "context.compacted"
    POLICY_EVALUATED = "policy.evaluated"


@dataclass(frozen=True, slots=True)
class RuntimeEvent:
    """一条结构化运行事件。

    必须绑定到会话或运行之一（`conversation_id` / `run_id` 至少一个非空），
    否则事件无法归属，追踪与恢复都会失去依据。
    """

    event_id: str
    event_type: EventType
    timestamp: str
    conversation_id: str | None = None
    run_id: str | None = None
    step_id: int | None = None
    tool_call_id: str | None = None
    model_request_id: str | None = None
    status: str | None = None
    duration_ms: int | None = None
    error_code: ErrorCode | None = None
    attributes: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.event_id:
            raise DomainValidationError("event_id 不能为空")
        if not isinstance(self.event_type, EventType):
            raise DomainValidationError(f"event_type 必须是 EventType，收到 {self.event_type!r}")
        parse_iso(self.timestamp)
        if not self.conversation_id and not self.run_id:
            raise DomainValidationError("conversation_id 与 run_id 至少有一个非空")
        if self.step_id is not None:
            if isinstance(self.step_id, bool) or not isinstance(self.step_id, int):
                raise DomainValidationError("step_id 必须是 int")
            if self.step_id < 0:
                raise DomainValidationError("step_id 不能为负")
        if self.duration_ms is not None:
            if isinstance(self.duration_ms, bool) or not isinstance(self.duration_ms, int):
                raise DomainValidationError("duration_ms 必须是 int")
            if self.duration_ms < 0:
                raise DomainValidationError("duration_ms 不能为负")
        if self.error_code is not None and not isinstance(self.error_code, ErrorCode):
            raise DomainValidationError("error_code 必须是 ErrorCode 或 None")
        object.__setattr__(self, "attributes", MappingProxyType(dict(self.attributes)))
