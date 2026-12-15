"""工具实现基类：参数校验、schema 派生、错误归一与输出上限。

约定（ADR-0003 §2）：参数模型是唯一事实源——`input_schema` 由 Pydantic 模型导出，
因此"给模型看的 schema"和"运行时校验"不可能漂移。
"""

from __future__ import annotations

import asyncio
import json
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar

from pydantic import BaseModel, ValidationError

from reliable_agent.domain.context import ToolContext
from reliable_agent.domain.errors import DomainValidationError, ErrorCode, ToolError
from reliable_agent.domain.ids import utc_now
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.tools import ToolFailure, ToolResult, ToolResultStatus


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """工具成功执行的产物。

    `truncated` 表示"结果被有意裁剪过"，调用方据此知道还有内容未展示；
    它不是错误，但必须让模型看得见。
    """

    output: Any
    truncated: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)


def to_input_schema(model: type[BaseModel]) -> Mapping[str, Any]:
    """从参数模型导出 M1 可用的 JSON Schema。

    M1 约定参数不嵌套（无 `$defs` / `$ref`），否则不同兼容供应商对 `$ref` 的处理差异
    会把问题带到运行时；需要复杂参数时应拆成多个工具（ADR-0003 §2）。
    """
    schema = dict(model.model_json_schema())
    schema.pop("title", None)

    if schema.get("type") != "object":
        raise DomainValidationError("工具参数模型的顶层类型必须是 object")
    if schema.get("additionalProperties") is not False:
        raise DomainValidationError(
            f"{model.__name__} 必须设置 model_config = ConfigDict(extra='forbid')"
        )
    if "$defs" in schema or "$ref" in json.dumps(schema, ensure_ascii=False):
        raise DomainValidationError(f"{model.__name__} 含嵌套定义（$defs/$ref），M1 不支持")
    return schema


def truncate_utf8(text: str, max_bytes: int) -> tuple[str, bool]:
    """按 UTF-8 字节上限截断，不产生半个字符；返回 (文本, 是否截断)。"""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    return encoded[:max_bytes].decode("utf-8", errors="ignore"), True


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for error in exc.errors()[:5]:
        location = ".".join(str(item) for item in error["loc"]) or "<root>"
        parts.append(f"{location}: {error['msg']}")
    return "; ".join(parts)


class DeclaredTool(ABC):
    """声明式工具：子类只写 `name/description/args_model` 与 `_run`。

    `name` / `description` / `risk` / `side_effect` 是**实例属性**（类体里给默认值），
    这样它们与 `Tool` Protocol 的变量声明结构一致；`input_schema` 在构造时由参数模型
    导出一次并缓存，避免每次调用都重新生成 JSON Schema。
    """

    name: str = ""
    description: str = ""
    args_model: ClassVar[type[BaseModel]]
    risk: Risk = Risk.LOW
    side_effect: SideEffect = SideEffect.NONE

    def __init__(self) -> None:
        self.input_schema: Mapping[str, Any] = to_input_schema(self.args_model)

    async def execute(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        """校验参数 → （有限重试下）执行 → 归一化错误与裁剪。异常不得穿透到循环层。

        重试只给 `side_effect=none` 的工具：有副作用的操作需要幂等键，M2 还没有，
        因此绝不自动重试（规范 §7.4）。
        """
        try:
            params = self.args_model.model_validate(dict(arguments))
        except ValidationError as exc:
            return ToolResult.failure(
                ctx.tool_call_id,
                ToolError.of(ErrorCode.INVALID_ARGUMENTS, _format_validation_error(exc)),
                metadata={"issues": [error["type"] for error in exc.errors()]},
            )

        max_attempts = 1
        if self.side_effect is SideEffect.NONE:
            max_attempts += ctx.config.max_retries

        attempt = 0
        result: ToolResult | None = None
        while attempt < max_attempts:
            attempt += 1
            ctx.cancel_token.raise_if_set()
            result = await self._execute_once(params, ctx)

            retryable = result.error is not None and result.error.retryable
            if not retryable or attempt >= max_attempts:
                break

            delay = ctx.config.retry_backoff_seconds * (2 ** (attempt - 1))
            if delay > 0:
                await asyncio.sleep(delay)

        assert result is not None  # max_attempts >= 1
        if attempt > 1:
            result = replace(result, metadata={**result.metadata, "attempts": attempt})
        return result

    async def _execute_once(self, params: BaseModel, ctx: ToolContext) -> ToolResult:
        """单次执行：套上超时并归一化所有预期/未预期错误。"""
        timeout = self._timeout_for(params, ctx)
        try:
            async with asyncio.timeout(timeout):
                outcome = await self._run(params, ctx)
        except TimeoutError:
            return ToolResult(
                call_id=ctx.tool_call_id,
                status=ToolResultStatus.TIMEOUT,
                error=ToolError.of(
                    ErrorCode.TIMEOUT,
                    f"工具执行超过 {timeout:g}s，已取消",
                    details={"timeout_seconds": timeout},
                ),
                metadata={"timeout_seconds": timeout},
            )
        except ToolFailure as failure:
            return ToolResult.failure(ctx.tool_call_id, failure.error)
        except asyncio.CancelledError:
            # 外层取消（用户取消 / task.cancel）必须向上传播，不能被当成超时吞掉。
            raise
        except OSError as exc:
            return ToolResult.failure(
                ctx.tool_call_id,
                ToolError.of(ErrorCode.EXECUTION_FAILED, f"文件系统错误: {exc.strerror or exc}"),
            )
        except Exception as exc:  # 边界兜底：把未预期异常映射为 internal_error，不静默吞掉
            return ToolResult.failure(
                ctx.tool_call_id,
                ToolError.of(
                    ErrorCode.INTERNAL_ERROR,
                    f"工具内部错误: {type(exc).__name__}: {exc}",
                ),
            )
        return self._wrap(ctx, outcome)

    def _timeout_for(self, params: BaseModel, ctx: ToolContext) -> float:
        """本次调用可用的时间预算：配置默认值，且不超过运行 deadline。"""
        timeout = ctx.config.default_timeout_seconds
        remaining = ctx.remaining_seconds(utc_now())
        if remaining is not None:
            timeout = min(timeout, remaining)
        return max(0.001, timeout)

    @abstractmethod
    async def _run(self, args: BaseModel, ctx: ToolContext) -> ToolOutcome:
        """执行工具主体。用 `cast(具体Args, args)` 拿到类型。"""

    # ---- 内部 -------------------------------------------------------------

    def _wrap(self, ctx: ToolContext, outcome: ToolOutcome) -> ToolResult:
        try:
            rendered = json.dumps(outcome.output, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return ToolResult.failure(
                ctx.tool_call_id,
                ToolError.of(ErrorCode.INTERNAL_ERROR, "工具输出不可序列化"),
            )

        metadata = dict(outcome.metadata)
        # 工具自身的预算按 max_output_bytes 计；这里放宽到 2 倍作为兜底，
        # 以吸收 JSON 信封（字段名、路径、行号等）的开销，避免正常裁剪反被判为超限。
        limit = ctx.config.max_output_bytes
        encoded = rendered.encode("utf-8")

        if len(encoded) > limit * 2:
            # 兜底：工具应当自行裁剪（read_file / search_text 会这么做），
            # 走到这里说明工具没处理，宁可丢结构也不能把无界输出塞进上下文。
            preview = encoded[:limit].decode("utf-8", errors="ignore")
            metadata["output_too_large"] = True
            metadata["original_bytes"] = len(encoded)
            return ToolResult(
                call_id=ctx.tool_call_id,
                status=ToolResultStatus.SUCCESS,
                output={
                    "truncated": True,
                    "reason": ErrorCode.OUTPUT_TOO_LARGE.value,
                    "preview": preview,
                },
                truncated=True,
                metadata=metadata,
            )

        return ToolResult(
            call_id=ctx.tool_call_id,
            status=ToolResultStatus.SUCCESS,
            output=outcome.output,
            truncated=outcome.truncated,
            metadata=metadata,
        )
