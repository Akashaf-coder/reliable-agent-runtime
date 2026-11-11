"""可控的假 Provider：让核心测试不联网也能确定性驱动模型行为（规范 §13 M1）。

设计目标只有三个：

1. **可脚本化**：按预设步骤返回响应或抛出故障。
2. **可断言**：完整录制每次请求，供测试检查"循环到底传了什么上下文"。
3. **可诊断**：剧本耗尽或期望不匹配时，错误信息要指出第几步、期望什么、实际是什么。

它刻意不模拟真实供应商的延迟分布或重试——那属于 M2 的故障注入测试，而不是这里。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from reliable_agent.domain.errors import ErrorCode, ProviderError
from reliable_agent.domain.messages import (
    ModelEvent,
    ModelRequest,
    ModelResponse,
    Role,
    ToolCall,
)


class FaultKind(StrEnum):
    """可注入的故障类型，对应规范 §7.3 的分类。"""

    TIMEOUT = "timeout"
    RATE_LIMIT = "rate_limit"
    TRANSIENT = "transient"
    FATAL = "fatal"


_FAULT_MAPPING: Final[Mapping[FaultKind, tuple[ErrorCode, bool]]] = {
    FaultKind.TIMEOUT: (ErrorCode.TIMEOUT, True),
    FaultKind.RATE_LIMIT: (ErrorCode.RATE_LIMITED, True),
    FaultKind.TRANSIENT: (ErrorCode.TRANSIENT_FAILURE, True),
    FaultKind.FATAL: (ErrorCode.INTERNAL_ERROR, False),
}


@dataclass(frozen=True, slots=True)
class Fault:
    """一次故障注入。`retryable` 来自故障类型，而不是由调用方猜。"""

    kind: FaultKind
    message: str = ""
    retry_after_seconds: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, FaultKind):
            raise ValueError(f"kind 必须是 FaultKind，收到 {self.kind!r}")

    def to_error(self) -> ProviderError:
        code, retryable = _FAULT_MAPPING[self.kind]
        message = self.message or f"注入的 {self.kind.value} 故障"
        return ProviderError(
            code,
            message,
            retryable=retryable,
            retry_after_seconds=self.retry_after_seconds,
        )


@dataclass(frozen=True, slots=True)
class Step:
    """剧本中的一步：返回一个响应，或抛出一个故障，二选一。

    `expect_model` / `expect_last_role` 用于在"循环传错了上下文"时立刻失败，
    而不是让测试在后面某处神奇地不对。
    """

    response: ModelResponse | None = None
    fault: Fault | None = None
    expect_model: str | None = None
    expect_last_role: Role | None = None
    delay_seconds: float = 0.0

    def __post_init__(self) -> None:
        if (self.response is None) == (self.fault is None):
            raise ValueError("Step 必须且只能提供 response 或 fault 之一")
        if self.delay_seconds < 0:
            raise ValueError("delay_seconds 不能为负")


class ScriptExhaustedError(RuntimeError):
    """剧本步数用尽，但循环仍在请求。通常意味着终止条件写错了。"""

    def __init__(self, call_index: int, total_steps: int, request: ModelRequest) -> None:
        self.call_index = call_index
        self.total_steps = total_steps
        last_role = request.messages[-1].role if request.messages else "<空>"
        super().__init__(
            f"剧本已耗尽：第 {call_index + 1} 次调用没有对应步骤（共 {total_steps} 步，"
            f"最后一条消息 role={last_role}）。请检查循环的终止条件或补充剧本。"
        )


class ScriptMismatchError(RuntimeError):
    """请求与剧本声明的期望不符。"""

    def __init__(self, call_index: int, field: str, expected: str, actual: str) -> None:
        self.call_index = call_index
        self.field = field
        super().__init__(
            f"第 {call_index + 1} 次调用的 {field} 不匹配：期望 {expected!r}，实际 {actual!r}"
        )


class FakeProvider:
    """按剧本返回响应的 Provider。"""

    __slots__ = ("_name", "_requests", "_steps")

    def __init__(self, steps: Sequence[Step] | None = None, *, name: str = "fake") -> None:
        self._steps: tuple[Step, ...] = tuple(steps or ())
        self._requests: list[ModelRequest] = []
        self._name = name

    # ---- 只读视图 ---------------------------------------------------------

    @property
    def name(self) -> str:
        return self._name

    @property
    def requests(self) -> tuple[ModelRequest, ...]:
        """已录制的请求（按调用顺序）。"""
        return tuple(self._requests)

    @property
    def call_count(self) -> int:
        return len(self._requests)

    @property
    def remaining_steps(self) -> int:
        return max(0, len(self._steps) - len(self._requests))

    # ---- ModelProvider ----------------------------------------------------

    async def complete(self, request: ModelRequest) -> ModelResponse:
        index = len(self._requests)
        self._requests.append(request)

        if index >= len(self._steps):
            raise ScriptExhaustedError(index, len(self._steps), request)

        step = self._steps[index]
        self._check_expectations(step, request, index)

        if step.delay_seconds:
            await asyncio.sleep(step.delay_seconds)

        if step.fault is not None:
            raise step.fault.to_error()

        assert step.response is not None  # Step 已保证二选一
        return step.response

    def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        raise NotImplementedError("流式在流式 ADR 落地前不实现（ADR-0003 §4）；请使用 complete()")

    # ---- 内部 -------------------------------------------------------------

    @staticmethod
    def _check_expectations(step: Step, request: ModelRequest, index: int) -> None:
        if step.expect_model is not None and request.model != step.expect_model:
            raise ScriptMismatchError(index, "model", step.expect_model, request.model)
        if step.expect_last_role is not None:
            actual: str = request.messages[-1].role if request.messages else "<空>"
            if actual != step.expect_last_role:
                raise ScriptMismatchError(index, "最后一条消息 role", step.expect_last_role, actual)


# ---- 构造剧本的便捷函数 ---------------------------------------------------


def text_step(content: str, *, finish_reason: str = "stop") -> Step:
    return Step(response=ModelResponse(text=content, tool_calls=[], finish_reason=finish_reason))


def tool_step(
    *calls: ToolCall,
    preamble: str | None = None,
    finish_reason: str = "tool_calls",
) -> Step:
    return Step(
        response=ModelResponse(
            text=preamble,
            tool_calls=list(calls),
            finish_reason=finish_reason,
        )
    )


def fault_step(
    kind: FaultKind,
    *,
    message: str = "",
    retry_after_seconds: float | None = None,
    delay_seconds: float = 0.0,
) -> Step:
    return Step(
        fault=Fault(kind, message=message, retry_after_seconds=retry_after_seconds),
        delay_seconds=delay_seconds,
    )
