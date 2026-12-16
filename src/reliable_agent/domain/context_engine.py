"""上下文预算与压缩的领域类型（规范 §6.5、§9；ADR-0007）。

这些类型只描述契约：`ContextBudget` 是输入约束，`PreparedContext` 是上下文引擎的
输出，`TokenEstimator` 是可替换的估算器接口。真正的组装与压缩逻辑在 application 层。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from reliable_agent.domain.digest import is_sha256_hex
from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.domain.messages import Message

if TYPE_CHECKING:
    from reliable_agent.domain.state import ConversationState

# 每条消息的固定开销（角色、分隔等），ADR-0003 §5 的 per_message_overhead。
PER_MESSAGE_OVERHEAD = 4


@dataclass(frozen=True, slots=True)
class ContextBudget:
    """一次上下文组装的预算（规范 §6.5）。

    `available_input_tokens` 必须为正：否则连最小的系统指令都放不下，
    这属于配置错误而不是运行时才能发现的失败。
    """

    max_input_tokens: int
    reserved_output_tokens: int
    safety_margin_tokens: int

    def __post_init__(self) -> None:
        for name in ("max_input_tokens", "reserved_output_tokens", "safety_margin_tokens"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise DomainValidationError(f"{name} 必须是 int")
            if value < 0:
                raise DomainValidationError(f"{name} 不能为负")
        if self.max_input_tokens <= 0:
            raise DomainValidationError("max_input_tokens 必须大于 0")
        if self.available_input_tokens <= 0:
            raise DomainValidationError(
                "可用输入预算必须大于 0："
                "max_input_tokens 需大于 reserved_output_tokens + safety_margin_tokens"
            )

    @property
    def available_input_tokens(self) -> int:
        """可用输入预算 = 模型上下文上限 - 预留输出 - 安全余量（规范 §9.2）。"""
        return self.max_input_tokens - self.reserved_output_tokens - self.safety_margin_tokens


@dataclass(frozen=True, slots=True)
class PreparedContext:
    """上下文引擎的输出：发给模型的消息 + 估算值 + 压缩记录。

    `manifest` 必须在压缩发生时记录策略、范围、保留项与估算器版本（ADR-0007 §1）；
    未压缩时可以是空映射。`compaction_applied` 为 True 时循环会写 `context.compacted` 事件。
    """

    messages: Sequence[Message]
    estimated_tokens: int
    compaction_applied: bool
    manifest: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        messages = tuple(self.messages)
        for message in messages:
            if not isinstance(message, Message):
                raise DomainValidationError("messages 只能包含 Message")
        object.__setattr__(self, "messages", messages)
        if not isinstance(self.estimated_tokens, int) or isinstance(self.estimated_tokens, bool):
            raise DomainValidationError("estimated_tokens 必须是 int")
        if self.estimated_tokens < 0:
            raise DomainValidationError("estimated_tokens 不能为负")
        if not isinstance(self.compaction_applied, bool):
            raise DomainValidationError("compaction_applied 必须是 bool")
        if not isinstance(self.manifest, Mapping):
            raise DomainValidationError("manifest 必须是 Mapping")
        object.__setattr__(self, "manifest", MappingProxyType(dict(self.manifest)))


@runtime_checkable
class TokenEstimator(Protocol):
    """可替换的 token 估算器（ADR-0003 §5、ADR-0007 §1）。

    `is_estimate` 恒为 True 的实现表示"无法获得精确计数，只能估算"；
    所有使用它的 manifest 必须如实标记，不得冒充供应商真实 usage。
    """

    version: str
    is_estimate: bool

    def estimate(self, text: str) -> int: ...


@runtime_checkable
class ContextEngine(Protocol):
    """组装模型上下文（规范 §6.5）。

    `prepare` 是纯函数：只读 `state`、不改它、不写事件；循环负责在压缩发生时写事件。
    """

    async def prepare(self, state: ConversationState, budget: ContextBudget) -> PreparedContext: ...


@dataclass(frozen=True, slots=True)
class ProjectInstructions:
    """一次加载到的项目指令（M3-T3）。

    `source` 是相对于 workspace 根的路径（目前只可能是 `AGENTS.md`）；
    `sha256` 与 `size_bytes` 用于 manifest 记录，让压缩结果可追溯到具体版本。
    """

    source: str
    content: str
    sha256: str
    size_bytes: int

    def __post_init__(self) -> None:
        if not self.source:
            raise DomainValidationError("source 不能为空")
        if not isinstance(self.content, str):
            raise DomainValidationError("content 必须是 str")
        if not is_sha256_hex(self.sha256):
            raise DomainValidationError("sha256 必须是 64 位十六进制摘要")
        if isinstance(self.size_bytes, bool) or not isinstance(self.size_bytes, int):
            raise DomainValidationError("size_bytes 必须是 int")
        if self.size_bytes < 0:
            raise DomainValidationError("size_bytes 不能为负")

    def to_manifest(self) -> dict[str, object]:
        """manifest 里记录项目指令来源与版本的字段。"""
        return {
            "source": self.source,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }


@runtime_checkable
class ProjectInstructionsLoader(Protocol):
    """加载项目指令（ADR-0007 §3）。没有指令时返回 None，不报错。"""

    async def load(self) -> ProjectInstructions | None: ...


@dataclass(frozen=True, slots=True)
class SummaryFields:
    """结构化摘要字段（规范 §9.4、ADR-0007 §5）。

    只放"已发生的事实"；没有信息的字段保持空字符串/空元组，不编造。
    """

    goal: str = ""
    completed: tuple[str, ...] = ()
    files_changed: tuple[str, ...] = ()
    decisions: tuple[str, ...] = ()
    open_issues: tuple[str, ...] = ()
    failed_attempts: tuple[str, ...] = ()
    next_step: str = ""
    pending_calls: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("goal", "next_step"):
            value = getattr(self, name)
            if not isinstance(value, str):
                raise DomainValidationError(f"{name} 必须是 str")
        for name in (
            "completed",
            "files_changed",
            "decisions",
            "open_issues",
            "failed_attempts",
            "pending_calls",
        ):
            value = getattr(self, name)
            if isinstance(value, str):
                raise DomainValidationError(f"{name} 必须是一组字符串，不能是单个字符串")
            try:
                items = tuple(value)
            except TypeError as exc:
                raise DomainValidationError(f"{name} 必须是可迭代的字符串序列") from exc
            for item in items:
                if not isinstance(item, str):
                    raise DomainValidationError(f"{name} 只能包含 str")
            object.__setattr__(self, name, items)

    def is_empty(self) -> bool:
        return not (
            self.goal
            or self.completed
            or self.files_changed
            or self.decisions
            or self.open_issues
            or self.failed_attempts
            or self.next_step
            or self.pending_calls
        )


@runtime_checkable
class Summarizer(Protocol):
    """把旧消息压缩成结构化摘要（ADR-0007 §5）。可替换为模型总结式实现。"""

    version: str

    async def summarize(
        self, state: ConversationState, messages: Sequence[Message]
    ) -> SummaryFields: ...
