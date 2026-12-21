"""确定性 Agent Loop（规范 §6.2）。

一次 `run()` 的骨架：

```text
acquire 会话租约（ADR-0004）
  └─ 循环：
       begin_step → Provider → 追加 assistant 消息
         ├─ 无工具调用 → COMPLETED（final_answer）
         └─ 有工具调用 → 逐个 Policy + 执行 → 追加 tool 消息
  释放租约
```

三条硬约束（都有测试守着）：

1. 每条 assistant 工具调用恰好对应一条同 `tool_call_id` 的 tool 消息；预算耗尽时
   为未执行的调用补一条"未执行"的合成结果，绝不留悬空调用（ADR-0005 §4）。
2. 每次外部调用前写意图事件、后写结果事件；事件写入失败不影响业务结果（规范 §6.8）。
3. 终止原因唯一决定运行状态（ADR-0005 §2）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from reliable_agent.domain.approval import (
    MAX_PREVIEW_CHARS,
    Approval,
    ApprovalDecision,
    ApprovalRequest,
)
from reliable_agent.domain.context import (
    CancelToken,
    ToolCallRecord,
    ToolContext,
    ToolRuntimeConfig,
)
from reliable_agent.domain.context_engine import ContextBudget, ContextEngine
from reliable_agent.domain.digest import stable_digest
from reliable_agent.domain.errors import (
    ErrorCode,
    ManualInterventionRequired,
    PersistenceError,
    ProviderError,
    ToolError,
)
from reliable_agent.domain.events import EventType, RuntimeEvent
from reliable_agent.domain.ids import new_id, to_iso
from reliable_agent.domain.messages import Message, ModelRequest, ModelResponse, ToolCall
from reliable_agent.domain.persistence import ClaimOutcome, ClaimResult, Persistence
from reliable_agent.domain.policy import PolicyDecision
from reliable_agent.domain.protocols import (
    ApprovalProvider,
    ConversationGuard,
    EventSink,
    ModelProvider,
    ToolRegistry,
)
from reliable_agent.domain.risk import SideEffect
from reliable_agent.domain.state import (
    ConversationState,
    LeaseLostError,
    RunLimits,
    RunNotActiveError,
    RunResult,
    RunStatus,
    RunTermination,
    ToolCallState,
)
from reliable_agent.domain.tools import ToolResult, ToolResultStatus

logger = logging.getLogger(__name__)

# 单条工具结果写进会话时的字符上限；工具自身已按字节裁剪，这里是第二道闸。
MAX_TOOL_MESSAGE_CHARS = 32_000

# 预算耗尽时补写的合成结果使用的提示语（ADR-0005 §4：必须写明"未执行"）。
_SKIPPED_REASONS: Mapping[RunTermination, str] = {
    RunTermination.MAX_TOOL_CALLS: "未执行：达到 max_tool_calls 上限",
    RunTermination.DEADLINE: "未执行：超过运行时间预算",
    RunTermination.CANCELLED: "未执行：运行已取消",
}


class DefaultAgentLoop:
    """M1 的唯一循环实现。"""

    def __init__(
        self,
        *,
        provider: ModelProvider,
        tools: ToolRegistry,
        guard: ConversationGuard,
        workspace_root: Path,
        model: str,
        read_roots: Sequence[Path] | None = None,
        events: EventSink | None = None,
        cancel_token: CancelToken | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
        tool_config: ToolRuntimeConfig | None = None,
        approver: ApprovalProvider | None = None,
        approval_timeout_seconds: float = 300.0,
        context_engine: ContextEngine | None = None,
        context_budget: ContextBudget | None = None,
        persistence: Persistence | None = None,
        now: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
    ) -> None:
        if not model:
            raise ValueError("model 不能为空")
        if not workspace_root.is_absolute():
            raise ValueError("workspace_root 必须是绝对路径")
        self._provider = provider
        self._tools = tools
        self._guard = guard
        self._workspace_root = workspace_root
        # 读根默认就是工作区；配置可以收窄（例如只允许读 src/）。
        self._read_roots = tuple(read_roots) if read_roots else (workspace_root,)
        self._model = model
        self._events = events
        self._cancel_token = cancel_token or CancelToken()
        self._temperature = temperature
        self._max_output_tokens = max_output_tokens
        self._tool_config = tool_config or ToolRuntimeConfig()
        # 没有审批人时一律拒绝：宁可不执行，也不静默放行（ADR-0006 §2）。
        self._approver = approver
        self._approval_timeout_seconds = approval_timeout_seconds
        if context_engine is not None and context_budget is None:
            raise ValueError("context_engine 需要 context_budget")
        self._context_engine = context_engine
        self._context_budget = context_budget
        self._persistence = persistence
        self._event_buffer: list[RuntimeEvent] = []
        self._holder: str | None = None
        self._now = now or (lambda: datetime.now(UTC))
        self._monotonic = monotonic or time.monotonic

    # ---- 主流程 -----------------------------------------------------------

    async def run(self, state: ConversationState, limits: RunLimits) -> RunResult:
        self._ensure_runnable(state)

        holder = f"{state.run_id}:{os.getpid()}:{new_id('h').split('_', 1)[1][:8]}"
        await self._guard.acquire(state.conversation_id, holder)
        self._holder = holder
        if self._persistence is not None:
            # 上次失败运行留下的未提交事件不能混进本次运行。
            self._event_buffer.clear()
        start_step = state.step
        try:
            approvals: list[Approval] = (
                list(await self._persistence.list_approvals(state.run_id))
                if self._persistence is not None
                else []
            )
            deadline_at = self._deadline_at(limits)
            self._enter_running(state)
            self._emit(EventType.RUN_STARTED, state, status=RunStatus.RUNNING.value)
            await self._checkpoint(state)
            return await self._run_until_terminal(
                state,
                limits,
                start_step=start_step,
                tool_calls_made=0,
                approvals=approvals,
                deadline_at=deadline_at,
            )
        finally:
            try:
                await self._guard.release(state.conversation_id, holder)
            finally:
                self._holder = None

    async def resume(
        self,
        state: ConversationState,
        limits: RunLimits,
        *,
        old_holder: str | None = None,
    ) -> RunResult:
        """恢复一个 RUNNING / WAITING_APPROVAL 的持久化 run（ADR-0008 §5）。

        先接管租约、写 run.resumed，再按 tool_call 表分类处理未完成工具调用，
        全部解决后从当前 step/messages 继续请求模型。发现未知副作用时标记
        UNKNOWN_OUTCOME、转 WAITING_APPROVAL 并抛 ManualInterventionRequired（不调用模型）。
        """
        if self._persistence is None:
            raise ValueError("resume 需要 persistence")
        if state.is_terminal:
            raise RunNotActiveError(state.status, "resume")
        if state.status not in (
            RunStatus.CREATED,
            RunStatus.RUNNING,
            RunStatus.WAITING_APPROVAL,
        ):
            raise RunNotActiveError(state.status, "resume")

        holder = f"{state.run_id}:{os.getpid()}:{new_id('h').split('_', 1)[1][:8]}"
        await self._guard.acquire(state.conversation_id, holder)
        self._holder = holder
        self._event_buffer.clear()
        start_step = state.step
        try:
            approvals = list(await self._persistence.list_approvals(state.run_id))
            deadline_at = self._deadline_at(limits)

            if state.status is RunStatus.WAITING_APPROVAL:
                manual_ids = self._manual_unknown_call_ids(state)
                if manual_ids:
                    self._emit(
                        EventType.RUN_RESUMED,
                        state,
                        status=state.status.value,
                        attributes={"old_holder": old_holder, "manual_intervention": True},
                    )
                    await self._checkpoint(state)
                    raise ManualInterventionRequired(state.conversation_id, manual_ids)
                state.resolve_approval()
            elif state.status is RunStatus.RUNNING:
                state.resume()
            else:
                state.start()

            self._emit(
                EventType.RUN_RESUMED,
                state,
                status=RunStatus.RUNNING.value,
                attributes={"old_holder": old_holder},
            )
            await self._checkpoint(state)

            pending = self._unresolved_tool_calls(state)
            if pending:
                await self._resume_pending_tool_calls(state, pending, approvals, deadline_at)

            return await self._run_until_terminal(
                state,
                limits,
                start_step=start_step,
                tool_calls_made=0,
                approvals=approvals,
                deadline_at=deadline_at,
            )
        finally:
            try:
                await self._guard.release(state.conversation_id, holder)
            finally:
                self._holder = None

    async def _run_until_terminal(
        self,
        state: ConversationState,
        limits: RunLimits,
        *,
        start_step: int,
        tool_calls_made: int,
        approvals: list[Approval],
        deadline_at: datetime | None,
    ) -> RunResult:
        try:
            while True:
                steps_used = state.step - start_step
                if steps_used >= limits.max_steps:
                    return await self._finish(
                        state,
                        RunTermination.MAX_STEPS,
                        steps=steps_used,
                        tool_calls=tool_calls_made,
                    )
                if deadline_at is not None and self._now() >= deadline_at:
                    return await self._finish(
                        state,
                        RunTermination.DEADLINE,
                        steps=steps_used,
                        tool_calls=tool_calls_made,
                    )
                if self._cancel_token.is_set():
                    return await self._finish(
                        state,
                        RunTermination.CANCELLED,
                        steps=steps_used,
                        tool_calls=tool_calls_made,
                    )

                step = state.begin_step()
                self._emit(EventType.STEP_STARTED, state, step=step)

                response = await self._call_model(state, step)
                self._append_assistant_message(state, response)
                await self._checkpoint(state)

                if not response.tool_calls:
                    return await self._finish(
                        state,
                        RunTermination.FINAL_ANSWER,
                        steps=state.step - start_step,
                        tool_calls=tool_calls_made,
                        text=response.text,
                    )

                stop: RunTermination | None = None
                executed_here = 0
                for call in response.tool_calls:
                    if (
                        limits.max_tool_calls is not None
                        and tool_calls_made + executed_here >= limits.max_tool_calls
                    ):
                        stop = RunTermination.MAX_TOOL_CALLS
                    elif deadline_at is not None and self._now() >= deadline_at:
                        stop = RunTermination.DEADLINE
                    elif self._cancel_token.is_set():
                        stop = RunTermination.CANCELLED

                    if stop is not None:
                        # 不留悬空调用：补一条明确写着"未执行"的合成结果。
                        self._append_tool_message(state, call, self._skipped_result(call.id, stop))
                        await self._checkpoint(state)
                        continue

                    result = await self._invoke_tool(state, call, step, deadline_at, approvals)
                    executed_here += 1
                    self._append_tool_message(state, call, result)
                    await self._checkpoint(state)

                tool_calls_made += executed_here
                if stop is not None:
                    return await self._finish(
                        state,
                        stop,
                        steps=state.step - start_step,
                        tool_calls=tool_calls_made,
                    )

        except LeaseLostError:
            # fencing 失败：停止并向上抛；不得当作普通工具失败继续执行或落终态。
            raise
        except ProviderError as exc:
            return await self._finish(
                state,
                RunTermination.FAILED,
                steps=state.step - start_step,
                tool_calls=tool_calls_made,
                error_code=exc.code,
                error_message=exc.message,
            )
        except asyncio.CancelledError:
            if not state.is_terminal:
                state.cancel()
                self._emit(
                    EventType.RUN_CANCELLED,
                    state,
                    status=RunTermination.CANCELLED.value,
                    attributes={"reason": "task cancellation"},
                )
                await self._checkpoint(state)
            raise
        except Exception as exc:  # 边界兜底：任何漏网异常都要落到 FAILED，不能留 RUNNING
            if state.is_terminal:
                raise  # 已收尾后出错说明是收尾逻辑本身的问题，不要掩盖
            error = ToolError.of(ErrorCode.INTERNAL_ERROR, f"{type(exc).__name__}: {exc}")
            return await self._finish(
                state,
                RunTermination.FAILED,
                steps=state.step - start_step,
                tool_calls=tool_calls_made,
                error_code=error.code,
                error_message=error.message,
            )

    def _deadline_at(self, limits: RunLimits) -> datetime | None:
        if limits.deadline_seconds is None:
            return None
        return self._now() + timedelta(seconds=limits.deadline_seconds)

    # ---- 恢复：未完成工具调用的分类处理 ------------------------------------

    @staticmethod
    def _unresolved_tool_calls(state: ConversationState) -> list[ToolCall]:
        resolved = {m.tool_call_id for m in state.messages if m.role == "tool" and m.tool_call_id}
        calls: list[ToolCall] = []
        for message in state.messages:
            if message.role != "assistant":
                continue
            raw = message.metadata.get("tool_calls")
            if not isinstance(raw, list):
                continue
            for item in raw:
                if not isinstance(item, Mapping):
                    continue
                call_id = item.get("id")
                name = item.get("name")
                arguments = item.get("arguments")
                if not isinstance(call_id, str) or not call_id or call_id in resolved:
                    continue
                if not isinstance(name, str) or not name:
                    continue
                calls.append(
                    ToolCall(
                        id=call_id,
                        name=name,
                        arguments=dict(arguments) if isinstance(arguments, Mapping) else {},
                    )
                )
        return calls

    @staticmethod
    def _manual_unknown_call_ids(state: ConversationState) -> tuple[str, ...]:
        ids: list[str] = []
        for message in state.messages:
            if (
                message.role == "tool"
                and message.tool_call_id
                and message.metadata.get("status") == ToolResultStatus.UNKNOWN_OUTCOME.value
            ):
                ids.append(message.tool_call_id)
        if state.pending_approval is not None and state.pending_approval in ids:
            return tuple(dict.fromkeys(ids))
        return ()

    async def _resume_pending_tool_calls(
        self,
        state: ConversationState,
        calls: Sequence[ToolCall],
        approvals: list[Approval],
        deadline_at: datetime | None,
    ) -> None:
        assert self._persistence is not None
        assert self._holder is not None
        step = max(1, state.step)
        claims: dict[str, ClaimResult | None] = {}
        for call in calls:
            claims[call.id] = await self._persistence.lookup_claim(call.id)

        uncertain: list[tuple[ToolCall, ClaimResult]] = []
        for call in calls:
            claim = claims[call.id]
            if claim is None:
                continue
            if claim.outcome is ClaimOutcome.ALREADY_CLAIMED:
                tool = self._tools.get(call.name)
                if tool is None or tool.side_effect is not SideEffect.NONE:
                    uncertain.append((call, claim))
            elif claim.outcome is ClaimOutcome.UNKNOWN_OUTCOME:
                uncertain.append((call, claim))

        if uncertain:
            unknown_ids: list[str] = []
            for call, claim in uncertain:
                if claim.outcome is ClaimOutcome.ALREADY_CLAIMED:
                    unknown_result = self._unknown_outcome_result(call)
                    await self._persistence.complete_tool_call(
                        call.id, unknown_result, holder=self._holder
                    )
                else:
                    assert claim.result is not None
                    unknown_result = claim.result
                self._emit(
                    EventType.TOOL_UNKNOWN_OUTCOME,
                    state,
                    step=step,
                    tool_call_id=call.id,
                    status=ToolResultStatus.UNKNOWN_OUTCOME.value,
                    attributes={"tool": call.name, "reason": "unknown_outcome_after_crash"},
                )
                self._append_tool_message(state, call, unknown_result)
                unknown_ids.append(call.id)
            state.wait_for_approval(unknown_ids[0])
            await self._checkpoint(state)
            raise ManualInterventionRequired(state.conversation_id, tuple(unknown_ids))

        for call in calls:
            claim = claims[call.id]
            if claim is None:
                result = await self._invoke_tool(state, call, step, deadline_at, approvals)
            elif claim.outcome in (
                ClaimOutcome.ALREADY_SUCCEEDED,
                ClaimOutcome.ALREADY_FAILED,
            ):
                assert claim.result is not None
                result = claim.result
                self._emit(
                    EventType.TOOL_COMPLETED,
                    state,
                    step=step,
                    tool_call_id=call.id,
                    status=result.status.value,
                    error_code=result.error.code if result.error is not None else None,
                    attributes={
                        "tool": call.name,
                        "truncated": result.truncated,
                        "recovered": True,
                    },
                )
            elif claim.outcome is ClaimOutcome.ALREADY_CLAIMED:
                # side_effect=none：只读、确定性工具可崩溃后重试（attempts += 1）
                await self._persistence.reclaim_tool_call(call.id, holder=self._holder)
                result = await self._invoke_tool(
                    state, call, step, deadline_at, approvals, preclaimed=True
                )
            else:
                raise PersistenceError(
                    f"tool_call {call.id!r} 的 claim 未能处理: {claim.outcome.value}"
                )
            self._append_tool_message(state, call, result)
            await self._checkpoint(state)

    @staticmethod
    def _unknown_outcome_result(call: ToolCall) -> ToolResult:
        return ToolResult(
            call_id=call.id,
            status=ToolResultStatus.UNKNOWN_OUTCOME,
            error=ToolError.of(
                ErrorCode.EXECUTION_FAILED,
                "工具调用在执行过程中崩溃，结果未知，可能已产生副作用；不自动重放，需人工确认",
            ),
            metadata={"reason": "unknown_outcome", "requires_manual_review": True},
        )

    # ---- 外部调用 ---------------------------------------------------------

    async def _call_model(self, state: ConversationState, step: int) -> ModelResponse:
        messages: tuple[Message, ...]
        if self._context_engine is not None:
            assert self._context_budget is not None
            prepared = await self._context_engine.prepare(state, self._context_budget)
            if prepared.compaction_applied:
                self._emit(
                    EventType.CONTEXT_COMPACTED,
                    state,
                    step=step,
                    attributes=dict(prepared.manifest),
                )
            messages = tuple(prepared.messages)
        else:
            messages = tuple(state.messages)

        request = ModelRequest(
            messages=messages,
            tools=self._tools.schemas(),
            model=self._model,
            temperature=self._temperature,
            max_output_tokens=self._max_output_tokens,
            request_id=new_id("req"),
        )
        self._emit(EventType.MODEL_REQUESTED, state, step=step, request_id=request.request_id)
        await self._checkpoint(state)

        started = self._monotonic()
        try:
            response = await self._provider.complete(request)
        except ProviderError as exc:
            self._emit(
                EventType.MODEL_RESPONDED,
                state,
                step=step,
                request_id=request.request_id,
                status="error",
                duration_ms=self._elapsed_ms(started),
                error_code=exc.code,
            )
            raise

        self._emit(
            EventType.MODEL_RESPONDED,
            state,
            step=step,
            request_id=request.request_id,
            status="ok",
            duration_ms=self._elapsed_ms(started),
            attributes={
                "tool_calls": len(response.tool_calls),
                "finish_reason": response.finish_reason,
            },
        )
        return response

    async def _invoke_tool(
        self,
        state: ConversationState,
        call: ToolCall,
        step: int,
        deadline_at: datetime | None,
        approvals: list[Approval],
        *,
        preclaimed: bool = False,
    ) -> ToolResult:
        """策略判定 →（必要时审批）→ claim → 执行 → complete → 返回结果。

        持久化模式下用 `preflight` 先判断会否真正执行：DENY/未知工具不 claim；
        REQUIRE_APPROVAL 审批通过后才 claim；ALLOW 先 claim 再 invoke。
        `persistence=None` 时保持 M1–M3 原路径（invoke 一次，必要时审批后再 invoke）。
        """
        self._emit(
            EventType.TOOL_PROPOSED,
            state,
            step=step,
            tool_call_id=call.id,
            attributes={"tool": call.name},
        )
        await self._checkpoint(state)

        started = self._monotonic()
        if self._persistence is None:
            result = await self._safe_invoke(state, call, step, deadline_at, approvals)
            if _needs_approval(result):
                result = await self._approval_round(state, call, step, deadline_at, approvals)
        else:
            try:
                decision = await self._tools.preflight(
                    call, self._tool_context(state, call, step, deadline_at, approvals)
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 与 _safe_invoke 的兜底口径一致
                result = self._invoke_exception_result(call, exc)
            else:
                if decision is not None and decision.decision is PolicyDecision.ALLOW:
                    result = await self._execute_with_claim(
                        state, call, step, deadline_at, approvals, preclaimed=preclaimed
                    )
                elif decision is not None and decision.decision is PolicyDecision.REQUIRE_APPROVAL:
                    result = await self._approval_round(
                        state, call, step, deadline_at, approvals, preclaimed=preclaimed
                    )
                else:
                    # DENY 或未知工具：不会执行，不创建 claim；invoke 返回精确结果。
                    result = await self._safe_invoke(state, call, step, deadline_at, approvals)

            if preclaimed:
                assert self._holder is not None
                # reclaim 后已有 CLAIMED 行；无论结果如何都要把最终结果写回 claim。
                # 已经由 _execute_with_claim 完成的调用这里是相同结果的幂等 no-op。
                await self._persistence.complete_tool_call(call.id, result, holder=self._holder)

        self._emit(
            EventType.TOOL_COMPLETED,
            state,
            step=step,
            tool_call_id=call.id,
            status=result.status.value,
            duration_ms=self._elapsed_ms(started),
            error_code=result.error.code if result.error is not None else None,
            attributes={"tool": call.name, "truncated": result.truncated},
        )
        return result

    async def _execute_with_claim(
        self,
        state: ConversationState,
        call: ToolCall,
        step: int,
        deadline_at: datetime | None,
        approvals: Sequence[Approval],
        *,
        preclaimed: bool = False,
    ) -> ToolResult:
        """只有 claim 返回 CLAIMED 才执行；已有终态结果直接复用，不重复执行。"""
        assert self._persistence is not None
        assert self._holder is not None
        if preclaimed:
            # 恢复时已 reclaim_tool_call：数据库里的 claim 已是 CLAIMED（attempts += 1）。
            self._emit(
                EventType.TOOL_CLAIMED,
                state,
                step=step,
                tool_call_id=call.id,
                attributes={"tool": call.name, "reclaimed": True},
            )
            result = await self._safe_invoke(state, call, step, deadline_at, approvals)
            await self._persistence.complete_tool_call(call.id, result, holder=self._holder)
            return result
        now = to_iso(self._now())
        record = ToolCallRecord(
            call_id=call.id,
            run_id=state.run_id,
            tool_name=call.name,
            args_digest=stable_digest(dict(call.arguments)),
            state=ToolCallState.CLAIMED,
            created_at=now,
            updated_at=now,
            attempts=0,
        )
        claim = await self._persistence.claim_tool_call(record, holder=self._holder)
        if claim.outcome is ClaimOutcome.CLAIMED:
            self._emit(
                EventType.TOOL_CLAIMED,
                state,
                step=step,
                tool_call_id=call.id,
                attributes={"tool": call.name},
            )
            result = await self._safe_invoke(state, call, step, deadline_at, approvals)
            await self._persistence.complete_tool_call(call.id, result, holder=self._holder)
            return result
        if claim.result is not None:
            # ALREADY_SUCCEEDED / ALREADY_FAILED / UNKNOWN_OUTCOME：使用存储结果。
            return claim.result
        raise PersistenceError(f"tool_call {call.id!r} 已处于 {claim.outcome.value}，拒绝重复执行")

    def _tool_context(
        self,
        state: ConversationState,
        call: ToolCall,
        step: int,
        deadline_at: datetime | None,
        approvals: Sequence[Approval],
    ) -> ToolContext:
        return ToolContext(
            run_id=state.run_id,
            conversation_id=state.conversation_id,
            step=step,
            tool_call_id=call.id,
            workspace_root=self._workspace_root,
            read_roots=self._read_roots,
            write_roots=(self._workspace_root,),
            cancel_token=self._cancel_token,
            config=self._tool_config,
            deadline_at=deadline_at,
            event_sink=self._events,
            approvals=tuple(approvals),
        )

    @staticmethod
    def _invoke_exception_result(call: ToolCall, exc: Exception) -> ToolResult:
        return ToolResult.failure(
            call.id,
            ToolError.of(
                ErrorCode.INTERNAL_ERROR,
                f"工具调用失败: {type(exc).__name__}: {exc}",
            ),
        )

    async def _safe_invoke(
        self,
        state: ConversationState,
        call: ToolCall,
        step: int,
        deadline_at: datetime | None,
        approvals: Sequence[Approval],
    ) -> ToolResult:
        ctx = self._tool_context(state, call, step, deadline_at, approvals)
        try:
            return await self._tools.invoke(call, ctx)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # 单条工具失败不中断循环
            return self._invoke_exception_result(call, exc)

    async def _approval_round(
        self,
        state: ConversationState,
        call: ToolCall,
        step: int,
        deadline_at: datetime | None,
        approvals: list[Approval],
        *,
        preclaimed: bool = False,
    ) -> ToolResult:
        tool = self._tools.get(call.name)
        if tool is None:  # 策略刚确认过工具存在，这里只做防御
            return ToolResult.failure(
                call.id, ToolError.of(ErrorCode.TOOL_NOT_FOUND, f"未注册的工具：{call.name}")
            )

        request = ApprovalRequest(
            approval_id=new_id("appr"),
            conversation_id=state.conversation_id,
            run_id=state.run_id,
            tool_call_id=call.id,
            tool_name=call.name,
            args_digest=stable_digest(dict(call.arguments)),
            risk=tool.risk,
            side_effect=tool.side_effect,
            preview=_preview(call.arguments),
            scope="once",
            timeout_seconds=self._approval_timeout_seconds,
        )

        state.wait_for_approval(request.approval_id)
        self._emit(
            EventType.TOOL_APPROVAL_REQUESTED,
            state,
            step=step,
            tool_call_id=call.id,
            attributes={
                "tool": call.name,
                "approval_id": request.approval_id,
                "risk": tool.risk.value,
                # 只留摘要前缀：事件里不出现参数原文（ADR-0006 §4）。
                "digest_prefix": request.digest_prefix,
            },
        )

        await self._checkpoint(state)

        decision, reason = await self._ask(request)
        state.resolve_approval()

        if decision is ApprovalDecision.APPROVED:
            approval = Approval(
                approval_id=request.approval_id,
                run_id=state.run_id,
                tool_call_id=call.id,
                args_digest=request.args_digest,
                scope=request.scope,
                granted_at=to_iso(self._now()),
            )
            approvals.append(approval)
            if self._persistence is not None:
                assert self._holder is not None
                await self._persistence.record_approval(approval, holder=self._holder)
            self._emit(
                EventType.TOOL_APPROVED,
                state,
                step=step,
                tool_call_id=call.id,
                attributes={
                    "tool": call.name,
                    "approval_id": request.approval_id,
                    "digest_prefix": request.digest_prefix,
                },
            )
            await self._checkpoint(state)
            if self._persistence is not None:
                return await self._execute_with_claim(
                    state, call, step, deadline_at, approvals, preclaimed=preclaimed
                )
            return await self._safe_invoke(state, call, step, deadline_at, approvals)

        self._emit(
            EventType.TOOL_DENIED,
            state,
            step=step,
            tool_call_id=call.id,
            status="denied",
            attributes={
                "tool": call.name,
                "approval_id": request.approval_id,
                "reason": reason or "approval_denied",
                "digest_prefix": request.digest_prefix,
            },
        )
        await self._checkpoint(state)
        return ToolResult(
            call_id=call.id,
            status=ToolResultStatus.DENIED,
            error=ToolError.of(
                ErrorCode.PERMISSION_DENIED,
                _denial_message(reason),
                details={
                    "reason": reason or "approval_denied",
                    "approval_id": request.approval_id,
                },
            ),
            metadata={"approval": reason or "approval_denied"},
        )

    async def _ask(self, request: ApprovalRequest) -> tuple[ApprovalDecision, str | None]:
        """等待人工决定。超时、无审批人、审批人异常一律按拒绝处理（fail-closed）。"""
        if self._approver is None:
            return ApprovalDecision.DENIED, "no_approver"
        try:
            async with asyncio.timeout(self._approval_timeout_seconds):
                decision = await self._approver.request(request)
        except TimeoutError:
            return ApprovalDecision.DENIED, "approval_timeout"
        except asyncio.CancelledError:
            raise
        except Exception:  # 审批人自身的 bug 不应升级成 run 失败
            logger.warning("审批人异常，按拒绝处理", exc_info=True)
            return ApprovalDecision.DENIED, "approver_error"
        if decision is ApprovalDecision.APPROVED:
            return ApprovalDecision.APPROVED, None
        return ApprovalDecision.DENIED, None

    # ---- 状态与消息 -------------------------------------------------------

    @staticmethod
    def _ensure_runnable(state: ConversationState) -> None:
        if state.is_terminal or state.status is RunStatus.WAITING_APPROVAL:
            raise RunNotActiveError(state.status, "run")

    @staticmethod
    def _enter_running(state: ConversationState) -> None:
        if state.status is RunStatus.CREATED:
            state.start()
        else:
            state.resume()

    def _append_assistant_message(self, state: ConversationState, response: ModelResponse) -> None:
        metadata: dict[str, Any] = {}
        if response.tool_calls:
            # 供应商适配层需要它重建 assistant 消息的 tool_calls 数组（T7），
            # 因此把调用细节放进 metadata，而不是改动 Message 的契约。
            metadata["tool_calls"] = [
                {"id": call.id, "name": call.name, "arguments": dict(call.arguments)}
                for call in response.tool_calls
            ]
        state.append_message(
            Message(
                id=new_id("msg"),
                role="assistant",
                content=response.text or "",
                created_at=to_iso(self._now()),
                metadata=metadata,
            )
        )

    def _append_tool_message(
        self, state: ConversationState, call: ToolCall, result: ToolResult
    ) -> None:
        state.append_message(
            Message(
                id=new_id("msg"),
                role="tool",
                content=self._render_tool_result(result),
                created_at=to_iso(self._now()),
                tool_call_id=call.id,
                metadata={"status": result.status.value, "truncated": result.truncated},
            )
        )

    @staticmethod
    def _render_tool_result(result: ToolResult) -> str:
        payload: dict[str, Any] = {
            "status": result.status.value,
            "truncated": result.truncated,
        }
        if result.error is not None:
            payload["error"] = {
                "code": result.error.code.value,
                "message": result.error.message,
                "retryable": result.error.retryable,
            }
            if result.error.details:
                # 命令输出、退出码这类证据必须让模型看到，否则无法自我修正。
                payload["error"]["details"] = dict(result.error.details)
        else:
            payload["output"] = result.output
        rendered = json.dumps(payload, ensure_ascii=False, default=str)
        if len(rendered) > MAX_TOOL_MESSAGE_CHARS:
            return rendered[:MAX_TOOL_MESSAGE_CHARS] + "…（结果过长，已截断）"
        return rendered

    @staticmethod
    def _skipped_result(call_id: str, reason: RunTermination) -> ToolResult:
        return ToolResult(
            call_id=call_id,
            status=ToolResultStatus.CANCELLED,
            error=ToolError.of(ErrorCode.CANCELLED, _SKIPPED_REASONS[reason]),
            metadata={"skipped": True, "termination": reason.value},
        )

    # ---- 收尾 -------------------------------------------------------------

    async def _finish(
        self,
        state: ConversationState,
        termination: RunTermination,
        *,
        steps: int,
        tool_calls: int,
        text: str | None = None,
        error_code: ErrorCode | None = None,
        error_message: str | None = None,
        emit_event: bool = True,
    ) -> RunResult:
        event_type = self._settle(state, termination, text)
        if emit_event:
            self._emit(
                event_type,
                state,
                status=termination.value,
                error_code=error_code,
                attributes={
                    "termination": termination.value,
                    "steps": steps,
                    "tool_calls": tool_calls,
                },
            )
        await self._checkpoint(state)
        return RunResult(
            run_id=state.run_id,
            conversation_id=state.conversation_id,
            termination=termination,
            steps=steps,
            tool_calls=tool_calls,
            text=text,
            error_code=error_code,
            error_message=error_message,
        )

    @staticmethod
    def _settle(
        state: ConversationState, termination: RunTermination, text: str | None
    ) -> EventType:
        if termination is RunTermination.FINAL_ANSWER:
            state.complete(summary=text)
            return EventType.RUN_COMPLETED
        if termination is RunTermination.CANCELLED:
            state.cancel()
            return EventType.RUN_CANCELLED
        if termination is RunTermination.FAILED:
            state.fail()
            return EventType.RUN_FAILED
        state.reach_limit(summary=termination.value)
        return EventType.RUN_LIMIT_REACHED

    # ---- 工具方法 ---------------------------------------------------------

    def _elapsed_ms(self, started: float) -> int:
        return max(0, int((self._monotonic() - started) * 1000))

    def _emit(
        self,
        event_type: EventType,
        state: ConversationState,
        *,
        step: int | None = None,
        tool_call_id: str | None = None,
        request_id: str | None = None,
        status: str | None = None,
        duration_ms: int | None = None,
        error_code: ErrorCode | None = None,
        attributes: Mapping[str, Any] | None = None,
    ) -> None:
        if self._events is None and self._persistence is None:
            return
        event = RuntimeEvent(
            event_id=new_id("evt"),
            event_type=event_type,
            timestamp=to_iso(self._now()),
            conversation_id=state.conversation_id,
            run_id=state.run_id,
            step_id=step,
            tool_call_id=tool_call_id,
            model_request_id=request_id,
            status=status,
            duration_ms=duration_ms,
            error_code=error_code,
            attributes=dict(attributes or {}),
        )
        if self._persistence is not None:
            self._event_buffer.append(event)
        if self._events is not None:
            try:
                self._events.emit(event)
            except Exception:  # 追踪后端失败不得改变业务结果（规范 §6.8）
                logger.warning("事件写入失败，已忽略", exc_info=True)

    async def _checkpoint(self, state: ConversationState) -> None:
        """把状态与自上次 checkpoint 以来的事件原子提交（ADR-0008 §4）。"""
        if self._persistence is None:
            return
        if self._holder is None:
            raise RuntimeError("没有活动租约，不能 checkpoint")
        version = await self._persistence.commit(
            state,
            state.version,
            tuple(self._event_buffer),
            holder=self._holder,
        )
        state.version = version
        self._event_buffer.clear()


# ---- 模块级工具函数 -------------------------------------------------------


def _needs_approval(result: ToolResult) -> bool:
    """注册表把「需要审批」表达成 denied + approval_required，这里据此识别。"""
    return (
        result.status is ToolResultStatus.DENIED
        and result.error is not None
        and result.error.code is ErrorCode.APPROVAL_REQUIRED
    )


def _preview(arguments: Mapping[str, Any]) -> str:
    """有界、脱敏的人类可读参数预览：只给人看，不进审计事件。"""
    try:
        rendered = json.dumps(dict(arguments), ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        rendered = str(dict(arguments))
    return rendered[:MAX_PREVIEW_CHARS] or "{}"


def _denial_message(reason: str | None) -> str:
    if reason == "approval_timeout":
        return "审批等待超时，已按拒绝处理"
    if reason == "no_approver":
        return "当前环境没有审批人，按拒绝处理"
    if reason == "approver_error":
        return "审批环节出错，按拒绝处理"
    return "人工拒绝了该工具调用"
