"""M5：WorkspaceGuard 快照、Git 未提交改动保护与真实 diff。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from reliable_agent.infrastructure.tools.workspace import WorkspaceGuard, WorkspaceGuardError


def test_guard_detects_drift_and_produces_diff(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("old\n", encoding="utf-8")
    guard = WorkspaceGuard(tmp_path)
    guard.reset()
    guard.check_write("a.txt")  # 初始干净

    (tmp_path / "a.txt").write_text("changed externally\n", encoding="utf-8")
    with pytest.raises(WorkspaceGuardError) as excinfo:
        guard.check_write("a.txt")
    assert excinfo.value.reason == "changed_during_run"

    guard.note_write("a.txt", b"changed externally\n")
    guard.check_write("a.txt")  # 工具登记后允许继续修改
    (tmp_path / "new.txt").write_text("new file\n", encoding="utf-8")
    diff = guard.unified_diff()
    assert "--- a/a.txt" in diff
    assert "+++ b/a.txt" in diff
    assert "changed externally" in diff
    assert "+++ b/new.txt" in diff


def test_guard_protects_preexisting_git_changes(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        )

    git("init")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (tmp_path / "clean.txt").write_text("clean\n", encoding="utf-8")
    (tmp_path / "dirty.txt").write_text("original\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "init")
    (tmp_path / "dirty.txt").write_text("user edit\n", encoding="utf-8")
    (tmp_path / "untracked.txt").write_text("new\n", encoding="utf-8")

    guard = WorkspaceGuard(tmp_path)
    guard.reset()

    guard.check_write("clean.txt")
    for protected in ("dirty.txt", "untracked.txt"):
        with pytest.raises(WorkspaceGuardError) as excinfo:
            guard.check_write(protected)
        assert excinfo.value.reason == "preexisting_worktree_changes"
    # 工具写入登记后不能抹掉"运行开始前已有改动"的保护（cleaned only via note_write
    # for paths the tool itself wrote）
    (tmp_path / "clean.txt").write_text("agent edit\n", encoding="utf-8")
    guard.note_write("clean.txt", b"agent edit\n")
    guard.check_write("clean.txt")


def test_guard_non_git_has_no_dirty_paths(tmp_path: Path) -> None:
    (tmp_path / "x.txt").write_text("x\n", encoding="utf-8")
    guard = WorkspaceGuard(tmp_path)
    guard.reset()
    guard.check_write("x.txt")
