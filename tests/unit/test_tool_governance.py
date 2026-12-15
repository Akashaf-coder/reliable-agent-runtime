"""工具执行治理（M2-T5）：基类级超时、有限重试、取消传播。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from reliable_agent.domain.context import ToolContext, ToolRuntimeConfig
from reliable_agent.domain.errors import DomainValidationError, ErrorCode, ToolError
from reliable_agent.domain.risk import SideEffect
from reliable_agent.domain.tools import ToolFailure, ToolResultStatus
from reliable_agent.infrastructure.tools.base import DeclaredTool, ToolOutcome
from tests.factories import make_tool_context


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str = "x"


class _FlakyTool(DeclaredTool):
    name = "flaky"
    description = "测试用"
    args_model = _Args

    def __init__(
        self,
        *,
        fail_times: int = 0,
        retryable: bool = True,
        side_effect: SideEffect = SideEffect.NONE,
        delay: float = 0.0,
    ) -> None:
        super().__init__()
        self.side_effect = side_effect
        self._fail_times = fail_times
        self._retryable = retryable
        self._delay = delay
        self.calls = 0

    async def _run(self, args: BaseModel, ctx: ToolContext) -> ToolOutcome:
        self.calls += 1
        if self._delay:
            await asyncio.sleep(self._delay)
        if self.calls <= self._fail_times:
            raise ToolFailure(
                ToolError.of(ErrorCode.TRANSIENT_FAILURE, "暂时失败", retryable=self._retryable)
            )
        return ToolOutcome(output={"calls": self.calls})


def _ctx(tmp_path: Path, **config: Any) -> ToolContext:
    base = make_tool_context(tmp_path)
    params: dict[str, Any] = {
        "default_timeout_seconds": base.config.default_timeout_seconds,
        "max_output_bytes": base.config.max_output_bytes,
        "max_retries": 2,
        "retry_backoff_seconds": 0.0,
    }
    params.update(config)
    return replace(base, config=ToolRuntimeConfig(**params))


# ---- 超时 -----------------------------------------------------------------


async def test_base_timeout_maps_to_timeout_status(tmp_path: Path) -> None:
    tool = _FlakyTool(delay=5)
    ctx = _ctx(tmp_path, default_timeout_seconds=0.05)

    result = await tool.execute({"value": "x"}, ctx)

    assert result.status is ToolResultStatus.TIMEOUT
    assert result.error is not None
    assert result.error.code is ErrorCode.TIMEOUT
    assert result.error.retryable is False


async def test_deadline_caps_the_tool_timeout(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    tool = _FlakyTool(delay=5)
    ctx = replace(
        _ctx(tmp_path, default_timeout_seconds=30.0),
        deadline_at=datetime.now(UTC) + timedelta(seconds=0.05),
    )

    result = await tool.execute({"value": "x"}, ctx)

    assert result.status is ToolResultStatus.TIMEOUT


async def test_external_cancellation_is_not_converted_to_timeout(tmp_path: Path) -> None:
    tool = _FlakyTool(delay=5)
    ctx = _ctx(tmp_path, default_timeout_seconds=30.0)

    task = asyncio.create_task(tool.execute({"value": "x"}, ctx))
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


async def test_cancel_token_is_checked_before_running(tmp_path: Path) -> None:
    tool = _FlakyTool()
    ctx = _ctx(tmp_path)
    ctx.cancel_token.set()

    with pytest.raises(asyncio.CancelledError):
        await tool.execute({"value": "x"}, ctx)

    assert tool.calls == 0


# ---- 重试 -----------------------------------------------------------------


async def test_retryable_failure_of_idempotent_tool_is_retried(tmp_path: Path) -> None:
    tool = _FlakyTool(fail_times=1, retryable=True)
    ctx = _ctx(tmp_path, max_retries=2)

    result = await tool.execute({"value": "x"}, ctx)

    assert result.status is ToolResultStatus.SUCCESS
    assert tool.calls == 2
    assert result.metadata["attempts"] == 2


async def test_retry_is_bounded(tmp_path: Path) -> None:
    tool = _FlakyTool(fail_times=99, retryable=True)
    ctx = _ctx(tmp_path, max_retries=2)

    result = await tool.execute({"value": "x"}, ctx)

    assert result.status is ToolResultStatus.ERROR
    assert result.error is not None
    assert result.error.code is ErrorCode.TRANSIENT_FAILURE
    assert tool.calls == 3  # 1 + 2
    assert result.metadata["attempts"] == 3


async def test_non_retryable_failure_is_not_retried(tmp_path: Path) -> None:
    tool = _FlakyTool(fail_times=1, retryable=False)
    ctx = _ctx(tmp_path, max_retries=2)

    result = await tool.execute({"value": "x"}, ctx)

    assert result.status is ToolResultStatus.ERROR
    assert tool.calls == 1


async def test_side_effecting_tool_is_never_retried(tmp_path: Path) -> None:
    tool = _FlakyTool(fail_times=1, retryable=True, side_effect=SideEffect.LOCAL_WRITE)
    ctx = _ctx(tmp_path, max_retries=2)

    result = await tool.execute({"value": "x"}, ctx)

    assert result.status is ToolResultStatus.ERROR
    assert tool.calls == 1


async def test_invalid_arguments_are_not_retried(tmp_path: Path) -> None:
    tool = _FlakyTool()
    ctx = _ctx(tmp_path, max_retries=2)

    result = await tool.execute({"value": 123}, ctx)

    assert result.error is not None
    assert result.error.code is ErrorCode.INVALID_ARGUMENTS
    assert tool.calls == 0


def test_retry_config_validation() -> None:
    with pytest.raises(DomainValidationError):
        ToolRuntimeConfig(max_retries=-1)
    with pytest.raises(DomainValidationError):
        ToolRuntimeConfig(retry_backoff_seconds=-0.1)


def test_retry_defaults() -> None:
    config = ToolRuntimeConfig()

    assert config.max_retries == 1
    assert config.retry_backoff_seconds == 0.1


async def test_result_metadata_kept_on_success_without_retry(tmp_path: Path) -> None:
    tool = _FlakyTool(fail_times=0)
    ctx = _ctx(tmp_path)

    result = await tool.execute({"value": "x"}, ctx)

    assert result.status is ToolResultStatus.SUCCESS
    assert "attempts" not in result.metadata
