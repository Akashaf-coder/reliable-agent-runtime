"""领域层：只依赖标准库的纯数据与契约。

依赖方向由 ADR-0001 规定：`domain` 不得 import `application`、`infrastructure`、
`interfaces`；违反由 `tests/unit/test_domain_purity.py` 拦截。
"""

from reliable_agent.domain.approval import (
    Approval,
    ApprovalDecision,
    ApprovalRequest,
)
from reliable_agent.domain.context import (
    CancelToken,
    PolicyContext,
    ToolCallRecord,
    ToolContext,
    ToolRuntimeConfig,
)
from reliable_agent.domain.context_engine import (
    PER_MESSAGE_OVERHEAD,
    ContextBudget,
    ContextEngine,
    PreparedContext,
    ProjectInstructions,
    ProjectInstructionsLoader,
    Summarizer,
    SummaryFields,
    TokenEstimator,
)
from reliable_agent.domain.errors import (
    ArtifactNotFoundError,
    ContextBudgetExceeded,
    DomainError,
    DomainValidationError,
    ErrorCode,
    ProjectInstructionsError,
    ProviderError,
    ToolError,
)
from reliable_agent.domain.events import EventType, RuntimeEvent
from reliable_agent.domain.messages import (
    Message,
    ModelEvent,
    ModelEventKind,
    ModelRequest,
    ModelResponse,
    ToolCall,
    Usage,
)
from reliable_agent.domain.policy import PolicyDecision, PolicyReason, PolicyResult
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.state import (
    TERMINAL_STATUSES,
    TERMINATION_TO_STATUS,
    ConversationBusyError,
    ConversationState,
    InvalidStateTransition,
    LeaseLostError,
    RunLimits,
    RunNotActiveError,
    RunResult,
    RunStatus,
    RunTermination,
    ToolCallState,
    is_transition_allowed,
)
from reliable_agent.domain.tools import Tool, ToolFailure, ToolResult, ToolResultStatus

__all__ = [
    "PER_MESSAGE_OVERHEAD",
    "TERMINAL_STATUSES",
    "TERMINATION_TO_STATUS",
    "Approval",
    "ApprovalDecision",
    "ApprovalRequest",
    "ArtifactNotFoundError",
    "CancelToken",
    "ContextBudget",
    "ContextBudgetExceeded",
    "ContextEngine",
    "ConversationBusyError",
    "ConversationState",
    "DomainError",
    "DomainValidationError",
    "ErrorCode",
    "EventType",
    "InvalidStateTransition",
    "LeaseLostError",
    "Message",
    "ModelEvent",
    "ModelEventKind",
    "ModelRequest",
    "ModelResponse",
    "PolicyContext",
    "PolicyDecision",
    "PolicyReason",
    "PolicyResult",
    "PreparedContext",
    "ProjectInstructions",
    "ProjectInstructionsError",
    "ProjectInstructionsLoader",
    "ProviderError",
    "Risk",
    "RunLimits",
    "RunNotActiveError",
    "RunResult",
    "RunStatus",
    "RunTermination",
    "RuntimeEvent",
    "SideEffect",
    "Summarizer",
    "SummaryFields",
    "TokenEstimator",
    "Tool",
    "ToolCall",
    "ToolCallRecord",
    "ToolCallState",
    "ToolContext",
    "ToolError",
    "ToolFailure",
    "ToolResult",
    "ToolResultStatus",
    "ToolRuntimeConfig",
    "Usage",
    "is_transition_allowed",
]
