"""模型—会话交互的领域类型（规范 §5、§6.1）。

核心层只认识这里的类型；供应商原始响应只允许作为 `provider_metadata` 诊断信息，
不得参与循环决策。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Final, Literal, get_args

from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.domain.ids import parse_iso

Role = Literal["system", "user", "assistant", "tool"]

_ROLES: Final[frozenset[str]] = frozenset(get_args(Role))


def _freeze(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """浅冻结映射，防止构造后被外部字典改写。"""
    return MappingProxyType(dict(payload))


@dataclass(frozen=True, slots=True)
class Message:
    """一条会话消息。

    约定：`role == "tool"` 必须带 `tool_call_id`，其余角色不得携带（工具结果靠它
    与 assistant 的工具调用配对，规范 §6.2 不变量）。
    """

    id: str
    role: Role
    content: str
    created_at: str
    tool_call_id: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id:
            raise DomainValidationError("message.id 不能为空")
        if self.role not in _ROLES:
            raise DomainValidationError(f"未知 role: {self.role!r}")
        if not isinstance(self.content, str):
            raise DomainValidationError("content 必须是 str")
        parse_iso(self.created_at)
        if self.role == "tool":
            if not self.tool_call_id:
                raise DomainValidationError("role=tool 的消息必须带 tool_call_id")
        elif self.tool_call_id is not None:
            raise DomainValidationError(f"role={self.role} 的消息不应带 tool_call_id")
        object.__setattr__(self, "metadata", _freeze(self.metadata))


@dataclass(frozen=True, slots=True)
class ToolCall:
    """模型发起的一次工具调用。"""

    id: str
    name: str
    arguments: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id:
            raise DomainValidationError("tool_call.id 不能为空")
        if not self.name:
            raise DomainValidationError("tool_call.name 不能为空")
        if not isinstance(self.arguments, Mapping):
            raise DomainValidationError("tool_call.arguments 必须是 Mapping")
        object.__setattr__(self, "arguments", _freeze(self.arguments))


@dataclass(frozen=True, slots=True)
class Usage:
    """供应商报告的 token 用量；未知时为 None，不得用 0 冒充。"""

    input_tokens: int | None = None
    output_tokens: int | None = None

    def __post_init__(self) -> None:
        for name, value in (
            ("input_tokens", self.input_tokens),
            ("output_tokens", self.output_tokens),
        ):
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int):
                raise DomainValidationError(f"{name} 必须是 int 或 None")
            if value < 0:
                raise DomainValidationError(f"{name} 不能为负")


@dataclass(frozen=True, slots=True)
class ModelResponse:
    """供应商无关的模型响应。"""

    text: str | None
    tool_calls: Sequence[ToolCall]
    finish_reason: str
    usage: Usage | None = None
    provider_metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.text is not None and not isinstance(self.text, str):
            raise DomainValidationError("text 必须是 str 或 None")
        if not isinstance(self.finish_reason, str) or not self.finish_reason:
            raise DomainValidationError("finish_reason 不能为空")
        if not isinstance(self.tool_calls, Sequence):
            raise DomainValidationError("tool_calls 必须是序列")
        object.__setattr__(self, "tool_calls", tuple(self.tool_calls))
        object.__setattr__(self, "provider_metadata", _freeze(self.provider_metadata))

    @property
    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)


@dataclass(frozen=True, slots=True)
class ModelRequest:
    """统一模型请求。"""

    messages: Sequence[Message]
    tools: Sequence[Mapping[str, Any]]
    model: str
    temperature: float | None = None
    max_output_tokens: int | None = None
    request_id: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.messages, Sequence) or not self.messages:
            raise DomainValidationError("messages 不能为空")
        for message in self.messages:
            if not isinstance(message, Message):
                raise DomainValidationError("messages 只能包含 Message")
        object.__setattr__(self, "messages", tuple(self.messages))
        object.__setattr__(self, "tools", tuple(_freeze(tool) for tool in self.tools))
        if not isinstance(self.model, str) or not self.model:
            raise DomainValidationError("model 不能为空")
        if self.temperature is not None:
            if not isinstance(self.temperature, (int, float)) or isinstance(self.temperature, bool):
                raise DomainValidationError("temperature 必须是数字")
            if not 0.0 <= float(self.temperature) <= 2.0:
                raise DomainValidationError("temperature 必须在 [0, 2] 内")
        if self.max_output_tokens is not None:
            if isinstance(self.max_output_tokens, bool) or not isinstance(
                self.max_output_tokens, int
            ):
                raise DomainValidationError("max_output_tokens 必须是 int")
            if self.max_output_tokens <= 0:
                raise DomainValidationError("max_output_tokens 必须大于 0")


class ModelEventKind(StrEnum):
    """流式事件类型占位。"""

    TEXT_DELTA = "text_delta"
    TOOL_CALL_DELTA = "tool_call_delta"
    USAGE = "usage"
    DONE = "done"


@dataclass(frozen=True, slots=True)
class ModelEvent:
    """流式事件占位类型。

    ADR-0003 §4 决定 M1–M2 不实现流式，因此这里只定义"能放进协议签名"的最小形状；
    真正的流式契约（事件序列如何归并成等价 `ModelResponse`）由实现流式时的 ADR 定稿。
    """

    kind: ModelEventKind
    payload: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ModelEventKind):
            raise DomainValidationError(f"kind 必须是 ModelEventKind，收到 {self.kind!r}")
        object.__setattr__(self, "payload", _freeze(self.payload))
