"""受限命令执行工具（规范 §8.3）。

M1 的边界由三件事组成，缺一不可：

1. **参数数组**：只用 `create_subprocess_exec`，没有 `shell=True` 这条路，
   所以 `;`、`|`、`$()` 都只是普通字符。
2. **命令白名单**：默认只允许极少数只读命令；`pytest` / `python3` 这类能执行任意代码的
   解释器默认不在名单里，需要操作者显式配置。
3. **进程组清理**：`start_new_session=True` 建独立进程组，超时用 `killpg` 整组杀掉，
   避免 `sleep` 之类的孙进程活下来。

已知限制（M2 用容器/沙箱处理）：参数里的符号链接无法解析到真实路径，
所以"工作区内的软链指向工作区外"仍可能被读取。这不是可以忽略的细节，
而是 "M1 只是分层防护、不是沙箱" 的具体体现。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import time
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar, cast

from pydantic import BaseModel, ConfigDict, Field

from reliable_agent.domain.context import ToolContext
from reliable_agent.domain.errors import ErrorCode, ToolError
from reliable_agent.domain.ids import utc_now
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.tools import ToolFailure
from reliable_agent.infrastructure.tools.base import DeclaredTool, ToolOutcome

# 默认只读命令：没有解释器、没有 rm、没有 mv。
DEFAULT_ALLOWLIST: tuple[str, ...] = ("ls", "cat", "head", "tail", "wc")

# 传给子进程的环境变量白名单；其余一律不继承（规范 §8.3）。
DEFAULT_ENV_ALLOWLIST: tuple[str, ...] = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TERM",
    "TMPDIR",
)

# 写进 ToolError.details 的输出上限；再大就会把工具消息撑爆。
MAX_DETAILS_BYTES = 16_000
_READ_CHUNK = 8192


class CommandArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    argv: list[str] = Field(
        min_length=1,
        max_length=32,
        description="命令与参数组成的数组，例如 ['ls', '-la', 'src']；不接受 shell 字符串",
    )
    timeout_seconds: float | None = Field(
        default=None, gt=0, le=120, description="可选超时；默认取运行时配置"
    )


class RunCommandTool(DeclaredTool):
    """在工作区内执行白名单命令。中风险、有本地副作用。"""

    name = "run_command"
    description = (
        "在工作区目录下执行一条白名单内的命令（仅参数数组，无 shell）。"
        "返回合并后的 stdout/stderr 与退出码；非零退出码会作为错误返回并附带输出。"
        "超时会终止整个进程组。"
    )
    args_model: ClassVar[type[BaseModel]] = CommandArgs
    risk = Risk.MEDIUM
    side_effect = SideEffect.LOCAL_WRITE

    def __init__(
        self,
        *,
        allowlist: Sequence[str] | None = None,
        env_allowlist: Sequence[str] | None = None,
    ) -> None:
        super().__init__()
        self._allowlist = frozenset(allowlist if allowlist is not None else DEFAULT_ALLOWLIST)
        self._env_allowlist = tuple(
            env_allowlist if env_allowlist is not None else DEFAULT_ENV_ALLOWLIST
        )

    @property
    def allowlist(self) -> frozenset[str]:
        return self._allowlist

    def _timeout_for(self, params: BaseModel, ctx: ToolContext) -> float:
        """命令允许用参数覆盖超时；基类仍会把它限制在运行 deadline 之内。"""
        requested = cast(CommandArgs, params).timeout_seconds or ctx.config.default_timeout_seconds
        return _resolve_timeout(requested, ctx)

    async def _run(self, args: BaseModel, ctx: ToolContext) -> ToolOutcome:
        params = cast(CommandArgs, args)
        executable = Path(params.argv[0]).name
        if executable not in self._allowlist:
            raise ToolFailure(
                ToolError.of(
                    ErrorCode.PERMISSION_DENIED,
                    f"命令 {executable!r} 不在白名单内（允许：{sorted(self._allowlist)}）",
                    details={"allowed": sorted(self._allowlist)},
                )
            )
        _guard_arguments(params.argv[1:])

        limit = min(ctx.config.max_output_bytes, MAX_DETAILS_BYTES)
        started = time.monotonic()

        proc = await asyncio.create_subprocess_exec(
            *params.argv,
            cwd=str(ctx.workspace_root),
            env=_build_env(self._env_allowlist),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        assert proc.stdout is not None

        try:
            output, truncated = await _drain(proc.stdout, limit)
            returncode = await proc.wait()
        except BaseException:
            # 基类的 asyncio.timeout 会取消这一协程；外层取消也会。
            # 任何提前退出都必须杀掉整个进程组，否则会留下孤儿进程。
            await _terminate_group(proc)
            raise

        duration_ms = int((time.monotonic() - started) * 1000)
        text = output.decode("utf-8", errors="replace")

        if returncode != 0:
            raise ToolFailure(
                ToolError.of(
                    ErrorCode.EXECUTION_FAILED,
                    f"命令以退出码 {returncode} 结束",
                    details={
                        "exit_code": returncode,
                        "output": text,
                        "truncated": truncated,
                        "duration_ms": duration_ms,
                    },
                )
            )

        return ToolOutcome(
            output={
                "argv": list(params.argv),
                "exit_code": returncode,
                "output": text,
                "truncated": truncated,
                "duration_ms": duration_ms,
            },
            truncated=truncated,
            metadata={"duration_ms": duration_ms},
        )


# ---- 内部工具 -------------------------------------------------------------


def _guard_arguments(arguments: Sequence[str]) -> None:
    """拒绝绝对路径与 `..` 段：命令参数不能指向工作区之外（尽力而为，见模块注释）。"""
    for argument in arguments:
        if "\x00" in argument:
            raise ToolFailure(ToolError.of(ErrorCode.PATH_OUT_OF_SCOPE, "命令参数包含非法字符"))
        candidate = Path(argument)
        if candidate.is_absolute():
            raise ToolFailure(
                ToolError.of(
                    ErrorCode.PATH_OUT_OF_SCOPE,
                    f"命令参数不能是绝对路径：{argument}",
                    details={"argument": argument},
                )
            )
        if ".." in candidate.parts:
            raise ToolFailure(
                ToolError.of(
                    ErrorCode.PATH_OUT_OF_SCOPE,
                    f"命令参数不能包含 '..'：{argument}",
                    details={"argument": argument},
                )
            )


def _resolve_timeout(requested: float | None, ctx: ToolContext) -> float:
    timeout = requested if requested is not None else ctx.config.default_timeout_seconds
    remaining = ctx.remaining_seconds(utc_now())
    if remaining is not None:
        timeout = min(timeout, remaining)
    return max(0.1, timeout)


def _build_env(allowlist: Sequence[str]) -> dict[str, str]:
    env = {key: os.environ[key] for key in allowlist if key in os.environ}
    env.setdefault("PATH", "/usr/bin:/bin")
    return env


async def _drain(stream: asyncio.StreamReader, limit: int) -> tuple[bytes, bool]:
    """读到 EOF，但只保留前 `limit` 字节；其余仍需读掉，否则子进程会阻塞在写管道上。"""
    chunks: list[bytes] = []
    size = 0
    truncated = False
    while True:
        chunk = await stream.read(_READ_CHUNK)
        if not chunk:
            break
        if size < limit:
            keep = chunk[: limit - size]
            chunks.append(keep)
            size += len(keep)
            if len(keep) < len(chunk):
                truncated = True
        else:
            truncated = True
    return b"".join(chunks), truncated


async def _terminate_group(proc: asyncio.subprocess.Process) -> None:
    """杀掉整个进程组：子进程可能又派生了孙进程。"""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    with contextlib.suppress(TimeoutError):  # pragma: no cover - 极端情况下内核未及时回收
        await asyncio.wait_for(proc.wait(), timeout=5.0)
