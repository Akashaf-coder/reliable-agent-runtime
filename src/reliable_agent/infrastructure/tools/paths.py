"""路径作用域与敏感文件判定（规范 §8.2）。

安全约束只有一条，但必须做实：**任何跨出读根的路径都不得被打开**。
这里同时处理三种绕过方式——`..`、绝对路径、指向根外的符号链接——做法是先 `resolve()`
到真实路径，再做前缀归属判断。仅比较字符串前缀是不安全的（`/root-evil` 会被
`/root` 误判为子路径），因此用 `Path.relative_to`。
"""

from __future__ import annotations

import fnmatch
from collections.abc import Iterator
from pathlib import Path

from reliable_agent.domain.context import ToolContext
from reliable_agent.domain.errors import ErrorCode, ToolError
from reliable_agent.domain.tools import ToolFailure

# 默认禁止读取的凭据类文件（规范 §8.2 要求默认覆盖常见凭据位置与环境文件）。
SENSITIVE_GLOBS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "credentials",
    "credentials.*",
)

# 明确允许的模板文件，避免把 `.env.example` 这类无害样例一并封死。
SAFE_EXCEPTIONS: frozenset[str] = frozenset({".env.example", ".env.sample", ".env.template"})

# 搜索时跳过的目录：无意义或体量大。
SKIPPED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        "dist",
        "build",
        ".eggs",
    }
)


def is_within(child: Path, root: Path) -> bool:
    """child 是否等于 root 或位于其下（两者都应是已 resolve 的绝对路径）。"""
    try:
        child.relative_to(root)
    except ValueError:
        return False
    return True


def is_sensitive(path: Path) -> bool:
    name = path.name
    if name in SAFE_EXCEPTIONS:
        return False
    return any(fnmatch.fnmatch(name, pattern) for pattern in SENSITIVE_GLOBS)


def resolve_read_path(raw_path: str, ctx: ToolContext) -> Path:
    """把工具收到的路径解析成"确定在读根内"的真实路径。

    失败一律抛 `ToolFailure(path_out_of_scope)`，绝不返回一个"也许可以"的路径。
    """
    if not raw_path or not raw_path.strip():
        raise ToolFailure(ToolError.of(ErrorCode.INVALID_ARGUMENTS, "path 不能为空"))
    if "\x00" in raw_path:
        raise ToolFailure(ToolError.of(ErrorCode.PATH_OUT_OF_SCOPE, "路径包含非法字符"))

    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = ctx.workspace_root / candidate

    resolved = candidate.resolve()
    roots = tuple(root.resolve() for root in ctx.read_roots)
    if not any(is_within(resolved, root) for root in roots):
        raise ToolFailure(
            ToolError.of(
                ErrorCode.PATH_OUT_OF_SCOPE,
                f"路径越界：{raw_path} 不在允许的读根内",
                details={"requested": raw_path},
            )
        )

    if is_sensitive(resolved):
        raise ToolFailure(
            ToolError.of(
                ErrorCode.PATH_OUT_OF_SCOPE,
                f"拒绝读取凭据类文件：{resolved.name}",
                details={"name": resolved.name},
            )
        )

    return resolved


def describe_path(path: Path, ctx: ToolContext) -> str:
    """优先返回相对工作区的路径，便于模型引用与用户阅读。"""
    root = ctx.workspace_root.resolve()
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return str(path)


def iter_searchable_files(ctx: ToolContext) -> Iterator[Path]:
    """按读根遍历可搜索文件：跳过噪声目录与敏感文件，不跟随目录符号链接。"""
    for root in ctx.read_roots:
        root_path = root.resolve()
        for dirpath, dirnames, filenames in root_path.walk(follow_symlinks=False):
            dirnames[:] = sorted(name for name in dirnames if name not in SKIPPED_DIRS)
            for filename in sorted(filenames):
                candidate = dirpath / filename
                if is_sensitive(candidate):
                    continue
                yield candidate
