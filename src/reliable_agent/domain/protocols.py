"""领域层的协作协议（ADR-0001：Protocol 属于 domain）。

这里的协议只描述核心层依赖的最小能力，具体实现放在 `application/` 或
`infrastructure/`。随着工单推进，`ModelProvider`、`ToolRegistry`、`Policy`、
`Persistence`、`Tracer` 也会加入本模块。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from reliable_agent.domain.approval import ApprovalDecision, ApprovalRequest
from reliable_agent.domain.events import RuntimeEvent
from reliable_agent.domain.messages import ModelEvent, ModelRequest, ModelResponse, ToolCall
from reliable_agent.domain.policy import PolicyResult

if TYPE_CHECKING:
    # context 依赖本模块的 EventSink / ArtifactStore，所以这里只能做类型期导入。
    from reliable_agent.domain.context import PolicyContext, ToolContext
    from reliable_agent.domain.state import ConversationState, RunLimits, RunResult
    from reliable_agent.domain.tools import Tool, ToolResult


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
class ModelProvider(Protocol):
    """把统一请求翻译成供应商调用，再返回供应商无关的响应（规范 §6.1）。

    实现只负责认证、格式转换、超时与解析；不得执行工具、修改会话或决定循环终止。
    `request_id` 在重试期间保持不变，每次尝试另记 `attempt_id`（tracing）。

    流式按 ADR-0003 §4 延后：实现可以保留该入口但必须显式 `NotImplementedError`，
    不允许返回空流伪装成"已支持"。
    """

    async def complete(self, request: ModelRequest) -> ModelResponse: ...

    def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]: ...


@runtime_checkable
class Policy(Protocol):
    """对工具调用做 allow / deny / require_approval 决策（规范 §6.6）。

    默认拒绝未知工具、越界路径与未分类副作用；只决策，不执行工具；
    结果必须写入审计事件。
    """

    async def evaluate(self, call: ToolCall, ctx: PolicyContext) -> PolicyResult: ...


@runtime_checkable
class Sandbox(Protocol):
    """隔离沙箱的能力探测（规范 §8.3；M2-T6）。

    M2 只定义"有没有可用的隔离层"这一件事；真正的容器执行面在引入适配器时
    再扩展接口，并需要新的 ADR（类型只增不减）。
    """

    name: str

    def probe(self) -> bool: ...


@runtime_checkable
class ApprovalProvider(Protocol):
    """向人请示一次工具调用（ADR-0006 §2）。

    实现不得修改会话、不得自行执行工具；它只回答"批准还是拒绝"。
    等待超时与取消由循环负责，实现不必自己计时。
    """

    async def request(self, request: ApprovalRequest) -> ApprovalDecision: ...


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


@runtime_checkable
class ToolRegistry(Protocol):
    """工具注册与分发（规范 §6.3）。

    对外只暴露 `invoke` 这一个执行入口——策略门控在这里发生，调用方无法绕过。

    `preflight` 只做策略判定、绝不执行工具（未知工具返回 None）。持久化循环用它在
    claim 之前判断是否会真正执行：DENY/未知工具不 claim，REQUIRE_APPROVAL 先审批，
    ALLOW 才 claim → invoke。`invoke` 仍会重新判定策略（唯一执行入口不绕过 Policy）。
    """

    def register(self, tool: Tool) -> None: ...

    def get(self, name: str) -> Tool | None: ...

    def schemas(self) -> Sequence[Mapping[str, Any]]: ...

    async def invoke(self, call: ToolCall, ctx: ToolContext) -> ToolResult: ...

    async def preflight(self, call: ToolCall, ctx: ToolContext) -> PolicyResult | None: ...


@runtime_checkable
class AgentLoop(Protocol):
    """驱动状态机，协调上下文、模型、工具、策略与追踪（规范 §6.2）。"""

    async def run(self, state: ConversationState, limits: RunLimits) -> RunResult: ...
