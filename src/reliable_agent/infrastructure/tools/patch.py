"""`apply_patch`：在 workspace 内应用普通文本 unified diff（M5，ADR-0009）。"""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, cast

from pydantic import BaseModel, ConfigDict, Field

from reliable_agent.domain.context import ToolContext
from reliable_agent.domain.errors import ErrorCode, ToolError
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.tools import ToolFailure
from reliable_agent.infrastructure.tools.base import DeclaredTool, ToolOutcome
from reliable_agent.infrastructure.tools.paths import is_sensitive, is_within
from reliable_agent.infrastructure.tools.workspace import WorkspaceGuard, WorkspaceGuardError


class ApplyPatchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patch: str = Field(
        min_length=1,
        max_length=200_000,
        description="unified diff 文本（---/+++/@@）；只能修改或新建 workspace 内的 UTF-8 文本文件",
    )


@dataclass(frozen=True, slots=True)
class _Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    old_lines: tuple[str, ...]
    new_lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _FilePatch:
    old_path: str | None
    new_path: str
    hunks: tuple[_Hunk, ...]


_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_unified_diff(text: str) -> tuple[_FilePatch, ...]:
    """解析 unified diff；格式错误抛 ValueError。仅支持修改与新建普通文本文件。"""
    lines = text.splitlines()
    files: list[_FilePatch] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            old_raw = _header_path(line[4:])
            new_raw = _header_path(lines[i + 1][4:])
            if new_raw == "/dev/null":
                raise ValueError("不支持删除文件（+++ /dev/null）")
            old_path = None if old_raw == "/dev/null" else _clean_path(old_raw)
            new_path = _clean_path(new_raw)
            if old_path is not None and old_path != new_path:
                raise ValueError("不支持重命名或跨文件移动（old/new 路径必须一致）")
            i += 2
            hunks: list[_Hunk] = []
            builder: _HunkBuilder | None = None
            while i < len(lines):
                current = lines[i]
                if (
                    current.startswith("--- ")
                    and i + 1 < len(lines)
                    and lines[i + 1].startswith("+++ ")
                ):
                    break
                if current.startswith("@@"):
                    if builder is not None:
                        hunks.append(builder.finish())
                    match = _HEADER.match(current)
                    if match is None:
                        raise ValueError(f"非法 hunk 头: {current!r}")
                    builder = _HunkBuilder(
                        old_start=int(match.group(1)),
                        old_count=int(match.group(2) or "1"),
                        new_start=int(match.group(3)),
                        new_count=int(match.group(4) or "1"),
                    )
                    i += 1
                    continue
                if builder is None:
                    if not current.strip():
                        i += 1
                        continue
                    raise ValueError(f"hunk 外出现非预期行: {current!r}")
                if current.startswith("\\ No newline"):
                    i += 1
                    continue
                if current == "":
                    builder.add(" ", "")
                elif current[0] in " +-":
                    builder.add(current[0], current[1:])
                else:
                    raise ValueError(f"hunk 内出现非法行: {current!r}")
                i += 1
            if builder is not None:
                hunks.append(builder.finish())
            if not hunks:
                raise ValueError(f"文件 {new_path} 没有 hunk")
            files.append(_FilePatch(old_path=old_path, new_path=new_path, hunks=tuple(hunks)))
            continue
        if not line.strip():
            i += 1
            continue
        raise ValueError(f"unexpected patch line: {line!r}")
    if not files:
        raise ValueError("patch 中没有文件段落")
    return tuple(files)


@dataclass(slots=True)
class _HunkBuilder:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    old_lines: list[str] | None = None
    new_lines: list[str] | None = None
    old_seen: int = 0
    new_seen: int = 0

    def __post_init__(self) -> None:
        self.old_lines = []
        self.new_lines = []

    def add(self, prefix: str, text: str) -> None:
        assert self.old_lines is not None and self.new_lines is not None
        if prefix == " ":
            self.old_lines.append(text)
            self.new_lines.append(text)
            self.old_seen += 1
            self.new_seen += 1
        elif prefix == "-":
            self.old_lines.append(text)
            self.old_seen += 1
        elif prefix == "+":
            self.new_lines.append(text)
            self.new_seen += 1

    def finish(self) -> _Hunk:
        assert self.old_lines is not None and self.new_lines is not None
        if self.old_seen != self.old_count or self.new_seen != self.new_count:
            raise ValueError(
                f"hunk 行数与头不符：old {self.old_seen}/{self.old_count}, "
                f"new {self.new_seen}/{self.new_count}"
            )
        return _Hunk(
            old_start=self.old_start,
            old_count=self.old_count,
            new_start=self.new_start,
            new_count=self.new_count,
            old_lines=tuple(self.old_lines),
            new_lines=tuple(self.new_lines),
        )


def _header_path(raw: str) -> str:
    return raw.split("\t", 1)[0].strip()


def _clean_path(raw: str) -> str:
    path = raw
    if path.startswith(("a/", "b/")):
        path = path[2:]
    candidate = Path(path)
    if not path or candidate.is_absolute() or ".." in candidate.parts or "\x00" in path:
        raise ValueError(f"补丁路径非法: {raw!r}")
    if any(part in {".git", ".runtime"} for part in candidate.parts):
        raise ValueError(f"补丁不允许修改 {path!r}")
    return candidate.as_posix()


def _resolve_target(rel: str, ctx: ToolContext) -> Path:
    workspace = ctx.workspace_root.resolve()
    candidate = (workspace / rel).resolve(strict=False)
    if not is_within(candidate, workspace):
        raise ToolFailure(
            ToolError.of(ErrorCode.PATH_OUT_OF_SCOPE, f"路径越界：{rel}", details={"path": rel})
        )
    roots = tuple(root.resolve() for root in ctx.write_roots)
    if not any(is_within(candidate, root) for root in roots):
        raise ToolFailure(
            ToolError.of(
                ErrorCode.PATH_OUT_OF_SCOPE, f"路径不在写根内：{rel}", details={"path": rel}
            )
        )
    if is_sensitive(candidate) or (workspace / rel).is_symlink():
        raise ToolFailure(
            ToolError.of(
                ErrorCode.PATH_OUT_OF_SCOPE,
                f"拒绝修改敏感或符号链接路径：{rel}",
                details={"path": rel},
            )
        )
    if candidate.exists() and not candidate.is_file():
        raise ToolFailure(ToolError.of(ErrorCode.EXECUTION_FAILED, f"目标不是普通文件：{rel}"))
    return candidate


class ApplyPatchTool(DeclaredTool):
    name = "apply_patch"
    description = (
        "在 workspace 内应用 unified diff 文本，修改或新建 UTF-8 文本文件。"
        "补丁 context 必须与文件当前内容精确匹配；运行开始前已有未提交改动的文件会被拒绝覆盖。"
        "失败时不会留下半截写入。成功返回 files_changed 与 hunks_applied。"
    )
    args_model: ClassVar[type[BaseModel]] = ApplyPatchArgs
    risk = Risk.MEDIUM
    side_effect = SideEffect.LOCAL_WRITE

    def __init__(self, *, guard: WorkspaceGuard) -> None:
        super().__init__()
        self._guard = guard

    async def _run(self, args: BaseModel, ctx: ToolContext) -> ToolOutcome:
        params = cast(ApplyPatchArgs, args)
        return await asyncio.to_thread(self._apply_sync, params, ctx)

    def _apply_sync(self, params: ApplyPatchArgs, ctx: ToolContext) -> ToolOutcome:
        try:
            patches = parse_unified_diff(params.patch)
        except ValueError as exc:
            raise ToolFailure(
                ToolError.of(ErrorCode.INVALID_ARGUMENTS, f"补丁格式非法：{exc}")
            ) from exc

        workspace = ctx.workspace_root.resolve()
        prepared: list[tuple[str, Path, bool, bytes, bytes]] = []
        hunks_applied_total = 0
        seen: set[str] = set()
        for file_patch in patches:
            if file_patch.new_path in seen:
                raise ToolFailure(
                    ToolError.of(
                        ErrorCode.INVALID_ARGUMENTS,
                        f"同一补丁中重复出现文件：{file_patch.new_path}",
                    )
                )
            seen.add(file_patch.new_path)
            path = _resolve_target(file_patch.new_path, ctx)
            rel = path.relative_to(workspace).as_posix()
            try:
                self._guard.check_write(rel)
            except WorkspaceGuardError as exc:
                raise ToolFailure(
                    ToolError.of(
                        ErrorCode.PERMISSION_DENIED,
                        str(exc),
                        details={"reason": exc.reason, "path": rel},
                    )
                ) from exc
            existed = path.exists()
            if file_patch.old_path is None and existed:
                raise ToolFailure(
                    ToolError.of(ErrorCode.EXECUTION_FAILED, f"新建文件已存在：{rel}")
                )
            original_bytes = path.read_bytes() if existed else b""
            try:
                original_text = original_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ToolFailure(
                    ToolError.of(ErrorCode.EXECUTION_FAILED, f"不是 UTF-8 文本：{rel}")
                ) from exc
            original_lines = original_text.splitlines()
            new_lines = list(original_lines)
            delta = 0
            for index, hunk in enumerate(file_patch.hunks, start=1):
                start_index = (hunk.old_start - 1 if hunk.old_start > 0 else 0) + delta
                if start_index < 0 or start_index + len(hunk.old_lines) > len(new_lines):
                    raise ToolFailure(
                        ToolError.of(
                            ErrorCode.EXECUTION_FAILED,
                            f"补丁 hunk 超出文件范围：{rel} (hunk {index})",
                            details={"path": rel, "hunk": index},
                        )
                    )
                if (
                    tuple(new_lines[start_index : start_index + len(hunk.old_lines)])
                    != hunk.old_lines
                ):
                    raise ToolFailure(
                        ToolError.of(
                            ErrorCode.EXECUTION_FAILED,
                            f"补丁 context 不匹配：{rel} (hunk {index})",
                            details={"path": rel, "hunk": index},
                        )
                    )
                new_lines[start_index : start_index + len(hunk.old_lines)] = list(hunk.new_lines)
                delta += len(hunk.new_lines) - len(hunk.old_lines)
                hunks_applied_total += 1
            had_trailing_newline = (not existed) or original_text.endswith("\n")
            new_text = "\n".join(new_lines)
            if new_lines and had_trailing_newline:
                new_text += "\n"
            new_bytes = new_text.encode("utf-8")
            prepared.append((rel, path, existed, original_bytes, new_bytes))

        written: list[tuple[str, Path, bool, bytes, bytes]] = []
        try:
            for item in prepared:
                rel, path, existed, original, new = item
                path.parent.mkdir(parents=True, exist_ok=True)
                fd, temp_name = tempfile.mkstemp(
                    dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
                )
                try:
                    with os.fdopen(fd, "wb") as handle:
                        handle.write(new)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(temp_name, path)
                except BaseException:
                    if os.path.exists(temp_name):
                        os.unlink(temp_name)
                    raise
                written.append(item)
        except BaseException as exc:
            for _rel, path, existed, original, _new in reversed(written):
                try:
                    if existed:
                        path.write_bytes(original)
                    elif path.exists():
                        path.unlink()
                except OSError:
                    pass
            if isinstance(exc, (OSError, RuntimeError)):
                raise ToolFailure(
                    ToolError.of(ErrorCode.EXECUTION_FAILED, f"写入文件失败：{exc}")
                ) from exc
            raise

        for rel, _path, _existed, _original, new in prepared:
            self._guard.note_write(rel, new)
        return ToolOutcome(
            output={
                "files_changed": [item[0] for item in prepared],
                "hunks_applied": hunks_applied_total,
            },
            metadata={"files_changed": [item[0] for item in prepared]},
        )
