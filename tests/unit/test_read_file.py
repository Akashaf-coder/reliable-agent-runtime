"""`read_file` 行为测试：行范围、错误归类、输出上限。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from reliable_agent.domain.context import ToolContext, ToolRuntimeConfig
from reliable_agent.domain.errors import ErrorCode
from reliable_agent.domain.tools import ToolResult, ToolResultStatus
from reliable_agent.infrastructure.tools import ReadFileTool
from tests.factories import make_tool_context

TOOL = ReadFileTool()


async def run(arguments: dict[str, object], ctx: ToolContext) -> ToolResult:
    return await TOOL.execute(arguments, ctx)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


async def test_reads_whole_file(tmp_path: Path) -> None:
    _write(tmp_path / "a.py", "line1\nline2\nline3\n")

    result = await run({"path": "a.py"}, make_tool_context(tmp_path))

    assert result.status is ToolResultStatus.SUCCESS
    assert result.truncated is False
    assert isinstance(result.output, dict)
    assert result.output["content"] == "line1\nline2\nline3"
    assert result.output["total_lines"] == 3
    assert result.output["path"] == "a.py"


async def test_reads_line_range(tmp_path: Path) -> None:
    _write(tmp_path / "a.txt", "one\ntwo\nthree\nfour\n")

    result = await run(
        {"path": "a.txt", "start_line": 2, "end_line": 3}, make_tool_context(tmp_path)
    )

    assert isinstance(result.output, dict)
    assert result.output["content"] == "two\nthree"
    assert result.output["start_line"] == 2
    assert result.output["end_line"] == 3
    assert result.metadata["lines_returned"] == 2


async def test_start_beyond_eof_returns_empty_content(tmp_path: Path) -> None:
    _write(tmp_path / "a.txt", "one\ntwo\n")

    result = await run({"path": "a.txt", "start_line": 99}, make_tool_context(tmp_path))

    assert result.status is ToolResultStatus.SUCCESS
    assert isinstance(result.output, dict)
    assert result.output["content"] == ""
    assert result.output["end_line"] == 0


@pytest.mark.parametrize(
    "arguments",
    [
        {"path": "a.txt", "start_line": 5, "end_line": 2},
        {"path": "a.txt", "start_line": 0},
        {"path": ""},
        {"start_line": 1},
        {"path": "a.txt", "extra": True},
    ],
)
async def test_invalid_arguments_are_reported_not_raised(
    tmp_path: Path, arguments: dict[str, object]
) -> None:
    _write(tmp_path / "a.txt", "one\n")

    result = await run(arguments, make_tool_context(tmp_path))

    assert result.status is ToolResultStatus.ERROR
    assert result.error is not None
    assert result.error.code is ErrorCode.INVALID_ARGUMENTS


async def test_missing_file_is_execution_failure(tmp_path: Path) -> None:
    result = await run({"path": "nope.txt"}, make_tool_context(tmp_path))

    assert result.error is not None
    assert result.error.code is ErrorCode.EXECUTION_FAILED


async def test_directory_is_not_a_file(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()

    result = await run({"path": "sub"}, make_tool_context(tmp_path))

    assert result.error is not None
    assert result.error.code is ErrorCode.EXECUTION_FAILED


async def test_binary_file_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "blob.bin").write_bytes(b"\xff\xfe\x00\x01binary")

    result = await run({"path": "blob.bin"}, make_tool_context(tmp_path))

    assert result.error is not None
    assert result.error.code is ErrorCode.EXECUTION_FAILED
    assert "UTF-8" in result.error.message


async def test_output_limit_truncates_and_flags(tmp_path: Path) -> None:
    _write(tmp_path / "big.txt", "\n".join(f"line {index}" for index in range(500)))
    ctx = replace(
        make_tool_context(tmp_path),
        config=ToolRuntimeConfig(default_timeout_seconds=5.0, max_output_bytes=200),
    )

    result = await run({"path": "big.txt"}, ctx)

    assert result.status is ToolResultStatus.SUCCESS
    assert result.truncated is True
    assert result.metadata["output_too_large"] is True
    assert "start_line" in result.metadata["hint"]
    assert isinstance(result.output, dict)
    assert len(result.output["content"].encode("utf-8")) <= 200


async def test_empty_file_is_readable(tmp_path: Path) -> None:
    _write(tmp_path / "empty.txt", "")

    result = await run({"path": "empty.txt"}, make_tool_context(tmp_path))

    assert result.status is ToolResultStatus.SUCCESS
    assert isinstance(result.output, dict)
    assert result.output["total_lines"] == 0
    assert result.output["content"] == ""
