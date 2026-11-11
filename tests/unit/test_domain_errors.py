"""错误分类契约：与规范 §7.3 表格逐项对齐（独立 oracle，不读实现常量）。"""

from __future__ import annotations

import pytest

from reliable_agent.domain.errors import (
    DomainError,
    DomainValidationError,
    ErrorCode,
    ToolError,
    default_retryable,
)

# (错误码, 默认可重试) —— 逐字摘自工程规范 §7.3。
SPEC_TABLE: tuple[tuple[str, bool], ...] = (
    ("invalid_arguments", False),
    ("tool_not_found", False),
    ("permission_denied", False),
    ("approval_required", False),
    ("path_out_of_scope", False),
    ("timeout", False),  # 规范标注"视工具而定"，默认保守取否
    ("cancelled", False),
    ("rate_limited", True),
    ("transient_failure", True),
    ("execution_failed", False),
    ("output_too_large", False),
    ("internal_error", False),
)


def test_error_code_covers_spec_table_exactly() -> None:
    assert {code.value for code in ErrorCode} == {value for value, _ in SPEC_TABLE}


@pytest.mark.parametrize(("value", "retryable"), SPEC_TABLE)
def test_default_retryable_matches_spec(value: str, retryable: bool) -> None:
    code = ErrorCode(value)
    assert default_retryable(code) is retryable


def test_tool_error_of_uses_default_retryable() -> None:
    error = ToolError.of(ErrorCode.RATE_LIMITED, "slow down")
    assert error.retryable is True
    assert error.details == {}


def test_tool_error_of_allows_override() -> None:
    error = ToolError.of(ErrorCode.TIMEOUT, "timed out", retryable=True, details={"seconds": 30})
    assert error.retryable is True
    assert error.details["seconds"] == 30


def test_tool_error_details_are_frozen() -> None:
    error = ToolError.of(ErrorCode.EXECUTION_FAILED, "boom")
    with pytest.raises(TypeError):
        error.details["injected"] = "x"  # type: ignore[index]


def test_tool_error_rejects_empty_message() -> None:
    with pytest.raises(DomainValidationError):
        ToolError(code=ErrorCode.EXECUTION_FAILED, message="", retryable=False)


def test_tool_error_rejects_string_code() -> None:
    with pytest.raises(DomainValidationError):
        ToolError(code="execution_failed", message="boom", retryable=False)  # type: ignore[arg-type]


def test_domain_validation_error_is_value_error() -> None:
    assert issubclass(DomainValidationError, ValueError)
    assert issubclass(DomainValidationError, DomainError)
