"""Coding workspace 保护与真实 diff（M5，ADR-0009）。

`WorkspaceGuard` 在每次运行开始时抓初始快照：
- git 仓库中已有未提交改动/未跟踪文件（`git status --porcelain`）的路径受保护，`apply_patch`
  拒绝对其写入（不覆盖用户已有工作）；
- 其他文件也以初始哈希为准：运行中文件若被外部改动而与基线不一致，同样拒绝覆盖；
- `unified_diff()` 给出相对初始快照的真实文本 diff，供 CLI/benchmark 报告。
"""

from __future__ import annotations

import difflib
import hashlib
import subprocess
from pathlib import Path

IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".runtime",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".hypothesis",
    }
)


class WorkspaceGuardError(Exception):
    """拒绝写入：已有用户改动或文件在运行期间发生变化。"""

    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(message)


def _scan_files(root: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    if not root.is_dir():
        return files
    import os

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in IGNORED_DIRS and not (Path(dirpath) / name).is_symlink()
        )
        for filename in sorted(filenames):
            candidate = Path(dirpath) / filename
            if candidate.is_symlink():
                continue
            try:
                data = candidate.read_bytes()
            except OSError:
                continue
            files[candidate.relative_to(root).as_posix()] = data
    return files


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class WorkspaceGuard:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self._initial: dict[str, bytes] = {}
        self._expected: dict[str, str] = {}
        self._dirty_at_start: set[str] = set()
        self._initialized = False

    def reset(self) -> None:
        self._initial = _scan_files(self.root)
        self._expected = {rel: _digest(data) for rel, data in self._initial.items()}
        self._dirty_at_start = _git_dirty_paths(self.root)
        self._initialized = True

    def _ensure(self) -> None:
        if not self._initialized:
            self.reset()

    def relative_path(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.root).as_posix()
        except ValueError as exc:
            raise WorkspaceGuardError("path_out_of_scope", f"路径不在工作区内：{path}") from exc

    def check_write(self, relative_path: str) -> None:
        self._ensure()
        if relative_path in self._dirty_at_start:
            raise WorkspaceGuardError(
                "preexisting_worktree_changes",
                f"文件 {relative_path} 在运行开始前已有未提交改动，拒绝覆盖（Git 状态保护）",
            )
        current = self._current_digest(relative_path)
        expected = self._expected.get(relative_path)
        if current != expected:
            raise WorkspaceGuardError(
                "changed_during_run",
                f"文件 {relative_path} 自运行开始后已被修改，拒绝覆盖",
            )

    def note_write(self, relative_path: str, data: bytes) -> None:
        self._expected[relative_path] = _digest(data)

    def _current_digest(self, relative_path: str) -> str | None:
        path = self.root / relative_path
        if not path.is_file() or path.is_symlink():
            return None
        try:
            return _digest(path.read_bytes())
        except OSError:
            return None

    def unified_diff(self) -> str:
        self._ensure()
        current = _scan_files(self.root)
        chunks: list[str] = []
        for rel in sorted(set(self._initial) | set(current)):
            before = self._initial.get(rel, b"")
            after = current.get(rel, b"")
            if before == after:
                continue
            try:
                before_text = before.decode("utf-8")
                after_text = after.decode("utf-8")
            except UnicodeDecodeError:
                continue
            old_name = f"a/{rel}" if rel in self._initial else "/dev/null"
            new_name = f"b/{rel}" if rel in current else "/dev/null"
            diff = difflib.unified_diff(
                before_text.splitlines(),
                after_text.splitlines(),
                fromfile=old_name,
                tofile=new_name,
                lineterm="",
            )
            chunks.extend(diff)
        return "\n".join(chunks) + ("\n" if chunks else "")


def _git_dirty_paths(root: Path) -> set[str]:
    if not (root / ".git").exists():
        return set()
    try:
        completed = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=root,
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    if completed.returncode != 0:
        return set()
    paths: set[str] = set()
    for line in completed.stdout.splitlines():
        if len(line) < 4:
            continue
        raw = line[3:]
        if " -> " in raw:
            raw = raw.split(" -> ", 1)[1]
        if raw.startswith('"') and raw.endswith('"'):
            raw = raw[1:-1]
        if raw:
            paths.add(raw)
    return paths
