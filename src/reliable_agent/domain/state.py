"""会话与运行状态、运行限制、工具调用记录状态机。

状态转换表见 ADR-0002：终态不可重新进入 RUNNING；`RUNNING -> RUNNING` 与
`WAITING_APPROVAL -> WAITING_APPROVAL` 是显式允许的自反转换（resume 与再次等待审批）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final, Self

from reliable_agent.domain.errors import DomainError, DomainValidationError, ErrorCode
from reliable_agent.domain.messages import Message


class RunStatus(StrEnum):
    """一次运行的状态（规范 §6.2 + ADR-0005）。"""

    CREATED = "CREATED"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    COMPLETED = "COMPLETED"
    LIMIT_REACHED = "LIMIT_REACHED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TERMINAL_STATUSES: Final[frozenset[RunStatus]] = frozenset(
    {RunStatus.COMPLETED, RunStatus.LIMIT_REACHED, RunStatus.FAILED, RunStatus.CANCELLED}
)

_ALLOWED_TRANSITIONS: Final[Mapping[RunStatus, frozenset[RunStatus]]] = {
    RunStatus.CREATED: frozenset({RunStatus.RUNNING, RunStatus.CANCELLED}),
    RunStatus.RUNNING: frozenset(
        {
            RunStatus.RUNNING,  # 崩溃恢复后的原地 resume
            RunStatus.WAITING_APPROVAL,
            RunStatus.COMPLETED,
            RunStatus.LIMIT_REACHED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }
    ),
    RunStatus.WAITING_APPROVAL: frozenset(
        {
            RunStatus.WAITING_APPROVAL,  # 多个待审批调用依次排队
            RunStatus.RUNNING,
            RunStatus.LIMIT_REACHED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }
    ),
    RunStatus.COMPLETED: frozenset(),
    RunStatus.LIMIT_REACHED: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.CANCELLED: frozenset(),
}


def is_transition_allowed(current: RunStatus, target: RunStatus) -> bool:
    """按 ADR-0002 的转换表判断是否合法。"""
    return target in _ALLOWED_TRANSITIONS[current]


class ToolCallState(StrEnum):
    """工具调用状态（规范 §10.2）。"""

    PROPOSED = "PROPOSED"
    APPROVAL_PENDING = "APPROVAL_PENDING"
    APPROVED = "APPROVED"
    CLAIMED = "CLAIMED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"


class InvalidStateTransition(DomainError):
    """试图执行转换表之外的转换。"""

    def __init__(self, current: RunStatus, target: RunStatus) -> None:
        self.current = current
        self.target = target
        super().__init__(f"非法状态转换: {current} -> {target}")


class RunNotActiveError(DomainError):
    """运行未处于允许该操作的状态（例如终态后又追加消息）。"""

    def __init__(self, status: RunStatus, operation: str) -> None:
        self.status = status
        self.operation = operation
        super().__init__(f"运行处于 {status}，不能执行 {operation}")


class ConversationBusyError(DomainError):
    """同一会话已有活跃 run（ADR-0004 §2：fail-closed，不排队）。"""

    def __init__(self, conversation_id: str, holder: str) -> None:
        self.conversation_id = conversation_id
        self.holder = holder
        super().__init__(f"会话 {conversation_id!r} 已有活跃 run（holder={holder}）")


class LeaseLostError(DomainError):
    """调用方不再持有会话租约，禁止继续写入（ADR-0004 §4 的 fencing 失败）。"""

    def __init__(self, conversation_id: str, holder: str) -> None:
        self.conversation_id = conversation_id
        self.holder = holder
        super().__init__(f"会话 {conversation_id!r} 的租约已不属于 {holder}，拒绝写入")


@dataclass(frozen=True, slots=True)
class RunLimits:
    """单次运行的硬限制（规范 §6.2）。

    `max_steps` 必须为正；`deadline_seconds` 与 `max_tool_calls` 为 None 表示不限制。
    """

    max_steps: int
    deadline_seconds: float | None = None
    max_tool_calls: int | None = None

    def __post_init__(self) -> None:
        if isinstance(self.max_steps, bool) or not isinstance(self.max_steps, int):
            raise DomainValidationError("max_steps 必须是 int")
        if self.max_steps <= 0:
            raise DomainValidationError("max_steps 必须大于 0")
        if self.deadline_seconds is not None:
            if not isinstance(self.deadline_seconds, (int, float)) or isinstance(
                self.deadline_seconds, bool
            ):
                raise DomainValidationError("deadline_seconds 必须是数字")
            if self.deadline_seconds <= 0:
                raise DomainValidationError("deadline_seconds 必须大于 0")
        if self.max_tool_calls is not None:
            if isinstance(self.max_tool_calls, bool) or not isinstance(self.max_tool_calls, int):
                raise DomainValidationError("max_tool_calls 必须是 int")
            if self.max_tool_calls <= 0:
                raise DomainValidationError("max_tool_calls 必须大于 0")


@dataclass(slots=True)
class ConversationState:
    """会话与运行的权威内存视图（规范 §6.4）。

    关键状态只能通过命名方法改变；字段本身可读，但直接赋值不受支持。
    """

    conversation_id: str
    run_id: str
    status: RunStatus = RunStatus.CREATED
    messages: list[Message] = field(default_factory=list)
    step: int = 0
    pending_approval: str | None = None
    summary: str | None = None
    facts: dict[str, Any] = field(default_factory=dict)
    version: int = 0

    def __post_init__(self) -> None:
        if not self.conversation_id:
            raise DomainValidationError("conversation_id 不能为空")
        if not self.run_id:
            raise DomainValidationError("run_id 不能为空")
        if not isinstance(self.status, RunStatus):
            raise DomainValidationError(f"status 必须是 RunStatus，收到 {self.status!r}")
        if self.step < 0:
            raise DomainValidationError("step 不能为负")
        if self.version < 0:
            raise DomainValidationError("version 不能为负")

    # ---- 查询 -------------------------------------------------------------

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    # ---- 状态迁移 ---------------------------------------------------------

    def start(self) -> None:
        """CREATED -> RUNNING。"""
        self._transition(RunStatus.RUNNING)

    def resume(self) -> None:
        """崩溃恢复后的原地重入（RUNNING -> RUNNING），见 ADR-0002 §5。"""
        if self.status is not RunStatus.RUNNING:
            raise InvalidStateTransition(self.status, RunStatus.RUNNING)
        self._transition(RunStatus.RUNNING)

    def wait_for_approval(self, approval_id: str) -> None:
        """进入/保持在等待审批状态，并记录当前待审批调用。"""
        if not approval_id:
            raise DomainValidationError("approval_id 不能为空")
        self._transition(RunStatus.WAITING_APPROVAL)
        self.pending_approval = approval_id

    def resolve_approval(self) -> None:
        """审批完成（通过或拒绝由调用方决定后续动作），回到 RUNNING。"""
        self._transition(RunStatus.RUNNING)
        self.pending_approval = None

    def complete(self, summary: str | None = None) -> None:
        self._transition(RunStatus.COMPLETED)
        self.pending_approval = None
        if summary is not None:
            self.summary = summary

    def reach_limit(self, summary: str | None = None) -> None:
        """预算耗尽（ADR-0005）：任务既未完成也不算失败。"""
        self._transition(RunStatus.LIMIT_REACHED)
        self.pending_approval = None
        if summary is not None:
            self.summary = summary

    def fail(self) -> None:
        self._transition(RunStatus.FAILED)
        self.pending_approval = None

    def cancel(self) -> None:
        self._transition(RunStatus.CANCELLED)
        self.pending_approval = None

    def _transition(self, target: RunStatus) -> None:
        if not is_transition_allowed(self.status, target):
            raise InvalidStateTransition(self.status, target)
        self.status = target

    # ---- 内容变更 ---------------------------------------------------------

    def begin_step(self) -> int:
        """开始新一步并返回步号（从 1 开始计数）。"""
        if self.status is not RunStatus.RUNNING:
            raise RunNotActiveError(self.status, "begin_step")
        self.step += 1
        return self.step

    def append_message(self, message: Message) -> None:
        """追加一条消息；终态运行不可再产生消息（规范 §14.2 不变量 2）。"""
        if self.is_terminal:
            raise RunNotActiveError(self.status, "append_message")
        if not isinstance(message, Message):
            raise DomainValidationError(f"期望 Message，收到 {type(message).__name__}")
        self.messages.append(message)

    def record_fact(self, key: str, value: Any) -> None:
        """记录一个可序列化的事实（规范 §6.4：facts 只存重建运行所需的结构化数据）。"""
        if not key:
            raise DomainValidationError("fact key 不能为空")
        try:
            json.dumps(value, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise DomainValidationError(f"fact {key!r} 不可 JSON 序列化") from exc
        self.facts[key] = value

    def to_snapshot(self) -> Self:
        """返回浅拷贝，供后续持久化使用（同一对象语义，不复制消息内容）。"""
        return type(self)(
            conversation_id=self.conversation_id,
            run_id=self.run_id,
            status=self.status,
            messages=list(self.messages),
            step=self.step,
            pending_approval=self.pending_approval,
            summary=self.summary,
            facts=dict(self.facts),
            version=self.version,
        )


class RunTermination(StrEnum):
    """运行为什么结束（规范 §6.2 + ADR-0005）。"""

    FINAL_ANSWER = "final_answer"
    MAX_STEPS = "max_steps"
    MAX_TOOL_CALLS = "max_tool_calls"
    DEADLINE = "deadline"
    CANCELLED = "cancelled"
    FAILED = "failed"


TERMINATION_TO_STATUS: Final[Mapping[RunTermination, RunStatus]] = {
    RunTermination.FINAL_ANSWER: RunStatus.COMPLETED,
    RunTermination.MAX_STEPS: RunStatus.LIMIT_REACHED,
    RunTermination.MAX_TOOL_CALLS: RunStatus.LIMIT_REACHED,
    RunTermination.DEADLINE: RunStatus.LIMIT_REACHED,
    RunTermination.CANCELLED: RunStatus.CANCELLED,
    RunTermination.FAILED: RunStatus.FAILED,
}


@dataclass(frozen=True, slots=True)
class RunResult:
    """一次 run 的结果摘要。

    不变量（ADR-0005 §2）：`termination` 唯一决定 `status`；`failed` 当且仅当带 `error_code`。
    这让"事件、状态、返回结果"三处永远讲同一个故事。
    """

    run_id: str
    conversation_id: str
    termination: RunTermination
    steps: int
    tool_calls: int
    text: str | None = None
    error_code: ErrorCode | None = None
    error_message: str | None = None

    def __post_init__(self) -> None:
        if not self.run_id or not self.conversation_id:
            raise DomainValidationError("run_id / conversation_id 不能为空")
        if not isinstance(self.termination, RunTermination):
            raise DomainValidationError(
                f"termination 必须是 RunTermination，收到 {self.termination!r}"
            )
        if self.steps < 0 or self.tool_calls < 0:
            raise DomainValidationError("steps / tool_calls 不能为负")
        failed = self.termination is RunTermination.FAILED
        if failed and self.error_code is None:
            raise DomainValidationError("termination=failed 必须带 error_code")
        if not failed and self.error_code is not None:
            raise DomainValidationError("只有 failed 终止才能带 error_code")

    @property
    def status(self) -> RunStatus:
        return TERMINATION_TO_STATUS[self.termination]
