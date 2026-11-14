"""路径作用域安全回归（规范 §8.2、§14.1 security regression）。

这里刻意覆盖三种绕过：`..`、绝对路径、符号链接。任何一条漏掉，
"只读工具"就会变成"读任意文件"。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.factories import make_tool_context

from reliable_agent.domain.errors import ErrorCode
from reliable_agent.domain.tools import ToolFailure, ToolResultStatus
from reliable_agent.infrastructure.tools import ReadFileTool
from reliable_agent.infrastructure.tools.paths import is_sensitive, resolve_read_path


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (root / "notes.md").write_text("hello\n", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("secret\n", encoding="utf-8")
    return root


def test_relative_path_inside_root_is_accepted(workspace: Path) -> None:
    resolved = resolve_read_path("src/app.py", make_tool_context(workspace))
    assert resolved == (workspace / "src" / "app.py").resolve()


def test_absolute_path_inside_root_is_accepted(workspace: Path) -> None:
    target = workspace / "notes.md"
    resolved = resolve_read_path(str(target), make_tool_context(workspace))
    assert resolved == target.resolve()


def test_parent_traversal_is_rejected(workspace: Path) -> None:
    with pytest.raises(ToolFailure) as excinfo:
        resolve_read_path("../outside.txt", make_tool_context(workspace))

    assert excinfo.value.error.code is ErrorCode.PATH_OUT_OF_SCOPE


def test_absolute_path_outside_root_is_rejected(workspace: Path, tmp_path: Path) -> None:
    with pytest.raises(ToolFailure) as excinfo:
        resolve_read_path(str(tmp_path / "outside.txt"), make_tool_context(workspace))

    assert excinfo.value.error.code is ErrorCode.PATH_OUT_OF_SCOPE


def test_symlink_escaping_root_is_rejected(workspace: Path, tmp_path: Path) -> None:
    link = workspace / "escape.txt"
    link.symlink_to(tmp_path / "outside.txt")

    with pytest.raises(ToolFailure) as excinfo:
        resolve_read_path("escape.txt", make_tool_context(workspace))

    assert excinfo.value.error.code is ErrorCode.PATH_OUT_OF_SCOPE


def test_symlink_inside_root_is_allowed(workspace: Path) -> None:
    link = workspace / "alias.md"
    link.symlink_to(workspace / "notes.md")

    resolved = resolve_read_path("alias.md", make_tool_context(workspace))

    assert resolved == (workspace / "notes.md").resolve()


def test_prefix_sibling_directory_is_not_treated_as_inside(tmp_path: Path) -> None:
    work = tmp_path / "work"
    evil = tmp_path / "work-evil"
    work.mkdir()
    evil.mkdir()
    (evil / "secret.txt").write_text("nope\n", encoding="utf-8")

    with pytest.raises(ToolFailure):
        resolve_read_path("../work-evil/secret.txt", make_tool_context(work))


@pytest.mark.parametrize("bad", ["", "   ", "a\x00b"])
def test_degenerate_paths_are_rejected(workspace: Path, bad: str) -> None:
    with pytest.raises(ToolFailure):
        resolve_read_path(bad, make_tool_context(workspace))


@pytest.mark.parametrize("name", [".env", ".env.local", "id_rsa", "server.pem", ".npmrc"])
def test_sensitive_files_are_recognized(name: str) -> None:
    assert is_sensitive(Path(name)) is True


@pytest.mark.parametrize("name", [".env.example", "readme.md", "app.py"])
def test_safe_files_are_recognized(name: str) -> None:
    assert is_sensitive(Path(name)) is False


async def test_read_file_refuses_sensitive_file(workspace: Path) -> None:
    (workspace / ".env").write_text("API_KEY=xxx\n", encoding="utf-8")

    result = await ReadFileTool().execute({"path": ".env"}, make_tool_context(workspace))

    assert result.status is ToolResultStatus.ERROR
    assert result.error is not None
    assert result.error.code is ErrorCode.PATH_OUT_OF_SCOPE


async def test_read_file_still_reads_env_example(workspace: Path) -> None:
    (workspace / ".env.example").write_text("API_KEY=\n", encoding="utf-8")

    result = await ReadFileTool().execute({"path": ".env.example"}, make_tool_context(workspace))

    assert result.status is ToolResultStatus.SUCCESS


async def test_read_file_cannot_escape_via_symlink(workspace: Path, tmp_path: Path) -> None:
    (workspace / "leak").symlink_to(tmp_path / "outside.txt")

    result = await ReadFileTool().execute({"path": "leak"}, make_tool_context(workspace))

    assert result.error is not None
    assert result.error.code is ErrorCode.PATH_OUT_OF_SCOPE
