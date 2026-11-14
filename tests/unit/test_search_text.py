"""`search_text` 行为测试：过滤、上限、噪声目录与敏感文件。"""

from __future__ import annotations

from pathlib import Path

from reliable_agent.domain.context import ToolContext
from reliable_agent.domain.errors import ErrorCode
from reliable_agent.domain.tools import ToolResult, ToolResultStatus
from reliable_agent.infrastructure.tools import SearchTextTool
from tests.factories import make_tool_context

TOOL = SearchTextTool()


async def run(arguments: dict[str, object], ctx: ToolContext) -> ToolResult:
    return await TOOL.execute(arguments, ctx)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _workspace(tmp_path: Path) -> Path:
    _write(tmp_path / "src" / "app.py", "import os\n# TODO: 接上配置\nprint('x')\n")
    _write(tmp_path / "docs" / "guide.md", "todo list\n")
    _write(tmp_path / ".git" / "config", "TODO in git\n")
    _write(tmp_path / "node_modules" / "lib.js", "// TODO vendored\n")
    _write(tmp_path / ".env", "TODO secret\n")
    return tmp_path


async def test_finds_matches_case_insensitively(tmp_path: Path) -> None:
    _workspace(tmp_path)

    result = await run({"query": "todo"}, make_tool_context(tmp_path))

    assert result.status is ToolResultStatus.SUCCESS
    assert isinstance(result.output, dict)
    paths = {match["path"] for match in result.output["matches"]}
    assert paths == {"src/app.py", "docs/guide.md"}


async def test_skips_noise_directories_and_sensitive_files(tmp_path: Path) -> None:
    _workspace(tmp_path)

    result = await run({"query": "TODO"}, make_tool_context(tmp_path))

    assert isinstance(result.output, dict)
    paths = {match["path"] for match in result.output["matches"]}
    assert not any(path.startswith(".git/") for path in paths)
    assert not any(path.startswith("node_modules/") for path in paths)
    assert ".env" not in paths


async def test_case_sensitive_search(tmp_path: Path) -> None:
    _workspace(tmp_path)

    result = await run({"query": "TODO", "case_sensitive": True}, make_tool_context(tmp_path))

    assert isinstance(result.output, dict)
    assert [match["path"] for match in result.output["matches"]] == ["src/app.py"]


async def test_glob_filter_limits_files(tmp_path: Path) -> None:
    _workspace(tmp_path)

    result = await run({"query": "todo", "glob": "*.md"}, make_tool_context(tmp_path))

    assert isinstance(result.output, dict)
    assert [match["path"] for match in result.output["matches"]] == ["docs/guide.md"]


async def test_line_numbers_are_one_based(tmp_path: Path) -> None:
    _workspace(tmp_path)

    result = await run({"query": "TODO: 接上配置"}, make_tool_context(tmp_path))

    assert isinstance(result.output, dict)
    assert result.output["matches"][0]["line"] == 2


async def test_result_limit_is_reported(tmp_path: Path) -> None:
    _write(tmp_path / "many.txt", "\n".join("needle" for _ in range(20)))

    result = await run({"query": "needle", "max_results": 3}, make_tool_context(tmp_path))

    assert isinstance(result.output, dict)
    assert result.output["count"] == 3
    assert result.output["limit_hit"] is True
    assert result.metadata["limit_hit"] is True


async def test_no_match_returns_empty_result(tmp_path: Path) -> None:
    _workspace(tmp_path)

    result = await run({"query": "不存在的词"}, make_tool_context(tmp_path))

    assert result.status is ToolResultStatus.SUCCESS
    assert isinstance(result.output, dict)
    assert result.output["count"] == 0
    assert result.output["limit_hit"] is False


async def test_invalid_arguments_are_reported(tmp_path: Path) -> None:
    cases: tuple[dict[str, object], ...] = (
        {"query": ""},
        {"query": "x", "max_results": 0},
        {"query": "x", "max_results": 501},
        {"query": "x", "unknown": 1},
    )
    for arguments in cases:
        result = await run(arguments, make_tool_context(tmp_path))
        assert result.error is not None
        assert result.error.code is ErrorCode.INVALID_ARGUMENTS


async def test_binary_files_are_skipped(tmp_path: Path) -> None:
    (tmp_path / "blob.bin").write_bytes(b"needle\x00\xff")
    _write(tmp_path / "text.txt", "needle\n")

    result = await run({"query": "needle"}, make_tool_context(tmp_path))

    assert isinstance(result.output, dict)
    assert [match["path"] for match in result.output["matches"]] == ["text.txt"]
