"""工具结果与工具契约的不变量（规范 §7.2 + ADR-0002）。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from reliable_agent.domain.context import ToolContext
from reliable_agent.domain.errors import DomainValidationError, ErrorCode
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.tools import Tool, ToolResult, ToolResultStatus
from tests.factories import make_tool_error


@pytest.mark.parametrize("status", [status.value for status in ToolResultStatus])
def test_all_statuses_are_accepted(status: str) -> None:
    enum_status = ToolResultStatus(status)
    error = None if enum_status is ToolResultStatus.SUCCESS else make_tool_error()
    if enum_status is ToolResultStatus.UNKNOWN_OUTCOME:
        error = None
    result = ToolResult(call_id="call_1", status=enum_status, error=error)
    assert result.status is enum_status


def test_success_forbids_error() -> None:
    with pytest.raises(DomainValidationError, match="success"):
        ToolResult(
            call_id="call_1",
            status=ToolResultStatus.SUCCESS,
            error=make_tool_error(),
        )


@pytest.mark.parametrize(
    "status",
    [
        ToolResultStatus.ERROR,
        ToolResultStatus.DENIED,
        ToolResultStatus.CANCELLED,
        ToolResultStatus.TIMEOUT,
    ],
)
def test_failure_statuses_require_error(status: ToolResultStatus) -> None:
    with pytest.raises(DomainValidationError, match="必须携带 error"):
        ToolResult(call_id="call_1", status=status)


def test_unknown_outcome_may_omit_error() -> None:
    result = ToolResult(call_id="call_1", status=ToolResultStatus.UNKNOWN_OUTCOME)
    assert result.error is None


def test_unknown_outcome_may_carry_diagnostic_error() -> None:
    result = ToolResult(
        call_id="call_1",
        status=ToolResultStatus.UNKNOWN_OUTCOME,
        error=make_tool_error(ErrorCode.INTERNAL_ERROR, "进程中途退出"),
    )
    assert result.error is not None


def test_result_rejects_unknown_status_string() -> None:
    with pytest.raises(DomainValidationError):
        ToolResult(call_id="call_1", status="ok")  # type: ignore[arg-type]


def test_success_factory_sets_truncated_flag() -> None:
    result = ToolResult.success("call_1", output="x" * 10, truncated=True)
    assert result.status is ToolResultStatus.SUCCESS
    assert result.truncated is True
    assert result.error is None


def test_failure_factory_keeps_status() -> None:
    result = ToolResult.failure(
        "call_1",
        make_tool_error(ErrorCode.PERMISSION_DENIED),
        status=ToolResultStatus.DENIED,
    )
    assert result.status is ToolResultStatus.DENIED
    assert result.error is not None


def test_result_metadata_is_frozen() -> None:
    result = ToolResult.success("call_1", metadata={"k": 1})
    with pytest.raises(TypeError):
        result.metadata["k"] = 2  # type: ignore[index]


def test_result_rejects_empty_call_id() -> None:
    with pytest.raises(DomainValidationError):
        ToolResult(call_id="", status=ToolResultStatus.SUCCESS)


# ---- Tool Protocol --------------------------------------------------------


class _StubTool:
    """最小工具实现，用于验证 Protocol 可被结构化满足。"""

    name = "read_file"
    description = "读取文件"
    input_schema: Mapping[str, Any] = {"type": "object", "properties": {}}
    risk = Risk.LOW
    side_effect = SideEffect.NONE

    async def execute(self, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        return ToolResult.success(ctx.tool_call_id, output=arguments)


def test_stub_tool_satisfies_protocol() -> None:
    assert isinstance(_StubTool(), Tool)


def test_risk_and_side_effect_values_match_spec() -> None:
    assert [risk.value for risk in Risk] == ["low", "medium", "high", "critical"]
    assert [effect.value for effect in SideEffect] == ["none", "local_write", "external_write"]
