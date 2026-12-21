"""应用装配层：把配置变成一次可执行的运行（T8）。

CLI 只负责参数解析与输出，所有"把谁装到哪里"的逻辑都在这里，避免 CLI 里出现
`new OpenAICompatibleProvider(...)` 这类散落的构造代码。
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from reliable_agent.application.agent_loop import DefaultAgentLoop
from reliable_agent.application.context_engine import DefaultContextEngine
from reliable_agent.application.conversation_guard import InMemoryConversationGuard
from reliable_agent.application.event_sinks import NullEventSink, RedactingEventSink
from reliable_agent.application.policy import StaticRiskPolicy
from reliable_agent.application.resume import ResumeOutcome, resume_conversation
from reliable_agent.application.summarizer import DeterministicSummarizer
from reliable_agent.application.token_estimator import HeuristicTokenEstimator
from reliable_agent.application.tool_registry import InMemoryToolRegistry
from reliable_agent.config import ConfigError, Settings
from reliable_agent.domain.events import RuntimeEvent
from reliable_agent.domain.ids import new_id, to_iso, utc_now
from reliable_agent.domain.messages import Message
from reliable_agent.domain.protocols import (
    ApprovalProvider,
    ConversationGuard,
    EventSink,
    ModelProvider,
    Sandbox,
)
from reliable_agent.domain.state import ConversationState, RunLimits, RunResult
from reliable_agent.infrastructure.artifacts import FileArtifactStore
from reliable_agent.infrastructure.instructions import FileInstructionsLoader
from reliable_agent.infrastructure.persistence import (
    SqliteConversationGuard,
    SqlitePersistence,
)
from reliable_agent.infrastructure.providers.openai_compat import OpenAICompatibleProvider
from reliable_agent.infrastructure.sandbox import UnavailableSandbox
from reliable_agent.infrastructure.tools import ReadFileTool, RunCommandTool, SearchTextTool


class AgentService:
    """一次进程内会话的装配与执行入口。"""

    def __init__(
        self,
        *,
        settings: Settings,
        workspace: Path,
        provider: ModelProvider | None = None,
        events: EventSink | None = None,
        guard: ConversationGuard | None = None,
        approver: ApprovalProvider | None = None,
        sandbox: Sandbox | None = None,
        persistence: SqlitePersistence | None = None,
    ) -> None:
        if not workspace.is_dir():
            raise ConfigError(f"工作区不存在或不是目录: {workspace}")
        self._settings = settings
        self._workspace = workspace.resolve()
        # 实时观察者同样先脱敏（持久化边界还会再脱敏一次作防御）。
        self._events: EventSink = RedactingEventSink(events or NullEventSink())
        if persistence is not None:
            self._persistence: SqlitePersistence | None = persistence
        elif settings.persistence.enabled:
            self._persistence = SqlitePersistence(
                self._resolve_persistence_path(settings.persistence.path)
            )
        else:
            self._persistence = None
        self._persistence_ready = False
        if guard is not None:
            self._guard = guard
        elif self._persistence is not None:
            self._guard = SqliteConversationGuard(self._persistence)
        else:
            self._guard = InMemoryConversationGuard()
        # 没有审批人时，中风险工具不注册，策略也不会放行（fail-closed）。
        self._approver = approver
        self._sandbox: Sandbox = sandbox or UnavailableSandbox()
        if settings.sandbox.required and not self._sandbox.probe():
            detail = getattr(self._sandbox, "reason", self._sandbox.name)
            raise ConfigError(
                f"配置要求沙箱，但当前没有可用的隔离层（{detail}）",
                field="sandbox.required",
            )
        self._provider = provider or self._build_provider()
        self._tools = self._build_registry()
        self._read_roots = self._resolve_roots(settings.tools.read_roots)
        self._context_engine = DefaultContextEngine(
            estimator=HeuristicTokenEstimator(),
            instructions_loader=FileInstructionsLoader(
                self._workspace,
                max_bytes=settings.context.project_instructions_max_bytes,
            ),
            artifact_store=FileArtifactStore(self._workspace / ".runtime" / "artifacts"),
            tool_schemas=self._tools.schemas,
            summarizer=DeterministicSummarizer(),
            max_tool_output_tokens=settings.context.max_tool_output_tokens,
            keep_recent_messages=settings.context.keep_recent_messages,
        )

    # ---- 装配 -------------------------------------------------------------

    def _build_provider(self) -> ModelProvider:
        provider = self._settings.provider
        if not provider.has_credentials:
            raise ConfigError(
                "缺少模型凭证：请设置环境变量 RAR_PROVIDER_API_KEY（配置文件里不允许出现密钥）",
                field="provider.api_key",
            )
        assert provider.api_key is not None
        return OpenAICompatibleProvider(
            base_url=provider.base_url,
            api_key=provider.api_key.get_secret_value(),
            timeout_seconds=provider.timeout_seconds,
            max_attempts=provider.max_attempts,
        )

    def _build_registry(self) -> InMemoryToolRegistry:
        policy = StaticRiskPolicy(allowed_medium_tools=self._settings.policy.allowed_medium_tools)
        registry = InMemoryToolRegistry(policy, sandbox=self._sandbox)
        registry.register(ReadFileTool())
        registry.register(SearchTextTool())
        # 中风险命令工具在两种情况下才注册：被配置预批准，或有审批人可逐次确认。
        # 两者都没有时不暴露——不给模型"调了也会被拒"的工具。
        if (
            "run_command" in self._settings.policy.allowed_medium_tools
            or self._approver is not None
        ):
            registry.register(
                RunCommandTool(allowlist=self._settings.tools.command_allowlist or None)
            )
        return registry

    def _resolve_persistence_path(self, raw: str) -> Path:
        path = Path(raw)
        if not path.is_absolute():
            path = self._workspace / path
        return path.resolve()

    async def _ensure_persistence(self) -> None:
        if self._persistence is not None and not self._persistence_ready:
            await self._persistence.initialize()
            self._persistence_ready = True

    def _resolve_roots(self, roots: Sequence[str]) -> tuple[Path, ...]:
        resolved: list[Path] = []
        for raw in roots:
            candidate = Path(raw)
            if not candidate.is_absolute():
                candidate = self._workspace / candidate
            resolved.append(candidate.resolve())
        return tuple(resolved)

    def _build_loop(self) -> DefaultAgentLoop:
        provider = self._settings.provider
        return DefaultAgentLoop(
            provider=self._provider,
            tools=self._tools,
            guard=self._guard,
            workspace_root=self._workspace,
            read_roots=self._read_roots,
            model=provider.model,
            events=self._events,
            tool_config=self._settings.tools.to_runtime_config(),
            approver=self._approver,
            approval_timeout_seconds=self._settings.policy.approval_timeout_seconds,
            context_engine=self._context_engine,
            context_budget=self._settings.context.to_budget(),
            persistence=self._persistence,
        )

    # ---- 执行 -------------------------------------------------------------

    def new_conversation(self) -> ConversationState:
        return ConversationState(
            conversation_id=new_id("conv"),
            run_id=new_id("run"),
        )

    async def ask(
        self,
        question: str,
        *,
        state: ConversationState | None = None,
        limits: RunLimits | None = None,
    ) -> RunResult:
        if not question.strip():
            raise ConfigError("问题不能为空")
        await self._ensure_persistence()
        conversation = state or self.new_conversation()
        conversation.append_message(
            Message(
                id=new_id("msg"),
                role="user",
                content=question,
                created_at=to_iso(utc_now()),
            )
        )
        return await self._build_loop().run(conversation, limits or self._settings.limits())

    async def resume(
        self,
        conversation_id: str,
        *,
        limits: RunLimits | None = None,
    ) -> ResumeOutcome:
        """从 SQLite 恢复一个持久化会话（M4-T6）。"""
        if self._persistence is None:
            raise ConfigError("恢复会话需要启用 SQLite 持久化（[persistence] enabled = true）")
        await self._ensure_persistence()
        return await resume_conversation(
            self._persistence,
            conversation_id,
            loop=self._build_loop(),
            limits=limits or self._settings.limits(),
        )

    async def aclose(self) -> None:
        closer = getattr(self._provider, "aclose", None)
        if closer is not None:
            await closer()

    # ---- 只读属性 ---------------------------------------------------------

    @property
    def workspace(self) -> Path:
        return self._workspace

    @property
    def tools(self) -> InMemoryToolRegistry:
        return self._tools

    @property
    def events(self) -> EventSink:
        return self._events


def format_event(event: RuntimeEvent) -> str:
    """单行事件摘要（CLI 用）。"""
    parts = [event.event_type.value, event.timestamp]
    if event.step_id is not None:
        parts.append(f"step={event.step_id}")
    if event.tool_call_id:
        parts.append(f"call={event.tool_call_id}")
    if event.status:
        parts.append(f"status={event.status}")
    if event.duration_ms is not None:
        parts.append(f"{event.duration_ms}ms")
    return " ".join(parts)
