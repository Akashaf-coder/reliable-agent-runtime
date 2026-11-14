"""事件写入端实现：内存录制与空实现。

Tracer（span 语义）属于 M4；M1 只需要"能记录事件"与"能什么都不做"两种实现。
"""

from __future__ import annotations

from reliable_agent.domain.events import EventType, RuntimeEvent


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
