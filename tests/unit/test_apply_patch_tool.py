"""M5：apply_patch unified diff 解析、路径边界、原子写入与 WorkspaceGuard 保护。"""

from __future__ import annotations

import difflib
from pathlib import Path

import pytest

from reliable_agent.domain.errors import ErrorCode
from reliable_agent.domain.tools import ToolResultStatus
from reliable_agent.infrastructure.tools.patch import ApplyPatchTool, parse_unified_diff
from reliable_agent.infrastructure.tools.workspace import WorkspaceGuard
from tests.factories import make_tool_context


def _diff(old: str, new: str, path: str = "a.txt") -> str:
    return (
        "\n".join(
            difflib.unified_diff(
                old.splitlines(),
                new.splitlines(),
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
                lineterm="",
            )
        )
        + "\n"
    )


def _tool(tmp_path: Path) -> tuple[ApplyPatchTool, WorkspaceGuard]:
    guard = WorkspaceGuard(tmp_path)
    guard.reset()
    return ApplyPatchTool(guard=guard), guard


async def test_apply_patch_modifies_file_and_tracks_guard(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello\nworld\n", encoding="utf-8")
    tool, guard = _tool(tmp_path)
    patch = "--- a/a.txt\n+++ b/a.txt\n@@ -1,2 +1,2 @@\n-hello\n+HELLO\n world\n"

    result = await tool.execute({"patch": patch}, make_tool_context(tmp_path))

    assert result.status is ToolResultStatus.SUCCESS
    assert isinstance(result.output, dict)
    assert result.output["files_changed"] == ["a.txt"]
    assert result.output["hunks_applied"] == 1
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "HELLO\nworld\n"
    assert "HELLO" in guard.unified_diff()


async def test_apply_patch_creates_new_file(tmp_path: Path) -> None:
    tool, _ = _tool(tmp_path)
    patch = "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1,2 @@\n+one\n+two\n"

    result = await tool.execute({"patch": patch}, make_tool_context(tmp_path))

    assert result.status is ToolResultStatus.SUCCESS
    assert (tmp_path / "new.txt").read_text(encoding="utf-8") == "one\ntwo\n"


async def test_apply_patch_fails_on_context_mismatch_without_partial_write(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("different\n", encoding="utf-8")
    tool, _ = _tool(tmp_path)
    patch = "--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-hello\n+HELLO\n"

    result = await tool.execute({"patch": patch}, make_tool_context(tmp_path))

    assert result.status is ToolResultStatus.ERROR
    assert result.error is not None and result.error.code is ErrorCode.EXECUTION_FAILED
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "different\n"


async def test_apply_patch_rolls_back_first_file_when_second_write_fails(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("old\n", encoding="utf-8")
    (tmp_path / "blocked").write_text("not a directory\n", encoding="utf-8")
    tool, _ = _tool(tmp_path)
    patch = (
        "--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-old\n+new\n"
        "--- /dev/null\n+++ b/blocked/new.txt\n@@ -0,0 +1 @@\n+x\n"
    )

    result = await tool.execute({"patch": patch}, make_tool_context(tmp_path))

    assert result.status is ToolResultStatus.ERROR
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "old\n"


@pytest.mark.parametrize(
    "path",
    ["../outside.txt", "/tmp/abs.txt", ".git/config", ".runtime/x", ".env"],
)
async def test_apply_patch_rejects_unsafe_paths(tmp_path: Path, path: str) -> None:
    tool, _ = _tool(tmp_path)
    patch = f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+x\n"

    result = await tool.execute({"patch": patch}, make_tool_context(tmp_path))

    assert result.status is ToolResultStatus.ERROR


async def test_apply_patch_rejects_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    (tmp_path / "link.txt").symlink_to(outside)
    tool, _ = _tool(tmp_path)
    patch = "--- /dev/null\n+++ b/link.txt\n@@ -0,0 +1 @@\n+x\n"

    result = await tool.execute({"patch": patch}, make_tool_context(tmp_path))

    assert result.status is ToolResultStatus.ERROR
    outside.unlink()


async def test_apply_patch_refuses_externally_changed_file(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    tool, _ = _tool(tmp_path)
    (tmp_path / "a.txt").write_text("user changed\n", encoding="utf-8")
    patch = "--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-hello\n+HELLO\n"

    result = await tool.execute({"patch": patch}, make_tool_context(tmp_path))

    assert result.status is ToolResultStatus.ERROR
    assert result.error is not None
    assert result.error.details["reason"] == "changed_during_run"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "user changed\n"


async def test_apply_patch_rejects_delete_and_malformed_patch(tmp_path: Path) -> None:
    tool, _ = _tool(tmp_path)
    with pytest.raises(ValueError):
        parse_unified_diff("not a patch")
    delete_patch = "--- a/a.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
    result = await tool.execute({"patch": delete_patch}, make_tool_context(tmp_path))
    assert result.status is ToolResultStatus.ERROR
