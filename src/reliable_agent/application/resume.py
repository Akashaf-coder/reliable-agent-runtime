"""恢复入口（M4-T6，ADR-0008 §5）。

`resume_conversation()` 从 SQLite 加载会话状态，按状态决定：
- 终态不可恢复（规范 §6.2）；
- CREATED 正常开始（走 `loop.run`）；
- RUNNING / WAITING_APPROVAL 走 `loop.resume`：接管租约、写 `run.resumed`，
  按 tool_call 表分类处理未完成调用；发现结果未知的副作用时返回"需要人工处理"结果，
  不调用模型、不自动重放。
"""

from __future__ import annotations

from dataclasses import dataclass

from reliable_agent.application.agent_loop import DefaultAgentLoop
from reliable_agent.domain.errors import ManualInterventionRequired, PersistenceError
from reliable_agent.domain.persistence import Persistence
from reliable_agent.domain.state import (
    ConversationState,
    RunLimits,
    RunNotActiveError,
    RunResult,
    RunStatus,
)


@dataclass(frozen=True, slots=True)
class ResumeOutcome:
    """一次恢复尝试的结果。

    `manual_intervention_required=True` 时 `result=None`，会话处于 WAITING_APPROVAL，
    `unknown_outcome_call_ids` 列出结果未知、不会自动重放的副作用调用。
    """

    conversation_id: str
    state: ConversationState
    result: RunResult | None = None
    manual_intervention_required: bool = False
    unknown_outcome_call_ids: tuple[str, ...] = ()


async def resume_conversation(
    persistence: Persistence,
    conversation_id: str,
    *,
    loop: DefaultAgentLoop,
    limits: RunLimits,
) -> ResumeOutcome:
    state = await persistence.load(conversation_id)
    if state is None:
        raise PersistenceError(f"会话不存在: {conversation_id!r}")
    if state.is_terminal:
        raise RunNotActiveError(state.status, "resume")

    if state.status is RunStatus.CREATED:
        result = await loop.run(state, limits)
        return ResumeOutcome(conversation_id=conversation_id, state=state, result=result)

    old_holder = await persistence.lease_holder(conversation_id)
    try:
        result = await loop.resume(state, limits, old_holder=old_holder)
    except ManualInterventionRequired as exc:
        return ResumeOutcome(
            conversation_id=conversation_id,
            state=state,
            result=None,
            manual_intervention_required=True,
            unknown_outcome_call_ids=exc.call_ids,
        )
    return ResumeOutcome(conversation_id=conversation_id, state=state, result=result)
