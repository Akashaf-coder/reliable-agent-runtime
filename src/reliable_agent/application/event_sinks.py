"""事件写入端实现：内存录制与空实现。

Tracer（span 语义）属于 M4；M1 只需要"能记录事件"与"能什么都不做"两种实现。
"""

from __future__ import annotations

from reliable_agent.domain.events import EventType, RuntimeEvent
from reliable_agent.domain.protocols import EventSink
from reliable_agent.domain.redaction import DEFAULT_MAX_STRING_LENGTH, redact_event


class NullEventSink:
    """丢弃所有事件。用于不关心追踪的测试与最小演示。"""

    def emit(self, event: RuntimeEvent) -> None:
        return None


class InMemoryEventSink:
    """按写入顺序保存事件，供测试与 CLI 查看。"""

    __slots__ = ("_events",)

    def __init__(self) -> None:
        self._events: list[RuntimeEvent] = []

    def emit(self, event: RuntimeEvent) -> None:
        self._events.append(event)

    @property
    def events(self) -> tuple[RuntimeEvent, ...]:
        return tuple(self._events)

    def types(self) -> tuple[EventType, ...]:
        return tuple(event.event_type for event in self._events)

    def of_type(self, event_type: EventType) -> tuple[RuntimeEvent, ...]:
        return tuple(event for event in self._events if event.event_type is event_type)

    def clear(self) -> None:
        self._events.clear()


class RedactingEventSink:
    """包装任意 EventSink：写出的每条事件先经统一脱敏/截断。

    持久化边界也会再脱敏一次（防御自定义 sink 绕过），这里用于实时观察者与第三方 sink。
    """

    __slots__ = ("_inner", "_max_string_length")

    def __init__(
        self,
        inner: EventSink,
        *,
        max_string_length: int = DEFAULT_MAX_STRING_LENGTH,
    ) -> None:
        if max_string_length < 1:
            raise ValueError("max_string_length 必须大于 0")
        self._inner = inner
        self._max_string_length = max_string_length

    @property
    def inner(self) -> EventSink:
        return self._inner

    def emit(self, event: RuntimeEvent) -> None:
        safe = redact_event(event, max_string_length=self._max_string_length)
        # inner 只需要满足 EventSink.emit；调用失败由上层 EventSink 约定处理。
        inner_emit = self._inner.emit
        inner_emit(safe)
