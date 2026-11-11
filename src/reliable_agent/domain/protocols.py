"""领域层的协作协议（ADR-0001：Protocol 属于 domain）。

这里的协议只描述核心层依赖的最小能力，具体实现放在 `application/` 或
`infrastructure/`。随着工单推进，`ModelProvider`、`ToolRegistry`、`Policy`、
`Persistence`、`Tracer` 也会加入本模块。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from reliable_agent.domain.events import RuntimeEvent


@runtime_checkable
class EventSink(Protocol):
    """只追加事件的写入端。

    刻意不提供读取或修改能力：工具与策略只能"报告发生了什么"，不能改写历史，
    也不能借此修改会话状态（规范 §4.2 禁止隐式副作用）。
    """

    def emit(self, event: RuntimeEvent) -> None: ...


@runtime_checkable
class ArtifactStore(Protocol):
    """超额工具输出的落盘引用，供上下文裁剪后按需取回（规范 §9.4 阶段一）。"""

    async def put(self, payload: bytes, *, media_type: str = "text/plain") -> str: ...

    async def get(self, ref: str) -> bytes: ...


@runtime_checkable
class ConversationGuard(Protocol):
    """会话级互斥（ADR-0004）。

    约束只有一条：同一 `conversation_id` 在同一时刻只能有一个 holder。拿不到就抛
    `ConversationBusyError`，不排队、不静默降级。M1–M3 用内存实现，M4 换成 SQLite
    租约，调用方无感知。
    """

    async def acquire(self, conversation_id: str, holder: str) -> None: ...

    def assert_held(self, conversation_id: str, holder: str) -> None: ...

    async def release(self, conversation_id: str, holder: str) -> None: ...
