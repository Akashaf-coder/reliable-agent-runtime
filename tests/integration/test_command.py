"""受限命令执行：白名单、参数守卫、超时与进程组清理（规范 §8.3）。

这些测试会真的启动子进程，因此标记为 integration。
"""

from __future__ import annotations

import ast
import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from tests.factories import make_tool_context

from reliable_agent.domain.errors import ErrorCode
from reliable_agent.domain.tools import ToolResult, ToolResultStatus
from reliable_agent.infrastructure.tools import RunCommandTool
from reliable_agent.infrastructure.tools.command import DEFAULT_ALLOWLIST

PYTHON = Path(sys.executable).name


class _SleeperUntilKilled:
    """等待被杀死；同时派生子进程，用来验证整组清理。"""

    def __init__(self, marker: str) -> None:
        self.marker = marker

    def code(self) -> str:
        return (
            "import subprocess, sys, time\n"
            f"subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', "
            f"'{self.marker}'])\n"
            "time.sleep(30)\n"
        )


async def run(arguments: dict[str, object], ctx: object, tool: RunCommandTool) -> ToolResult:
    return await tool.execute(arguments, ctx)  # type: ignore[arg-type]


def _tool(
    *, allowlist: list[str] | None = None, env_allowlist: list[str] | None = None
) -> RunCommandTool:
    return RunCommandTool(allowlist=allowlist, env_allowlist=env_allowlist)


def test_default_allowlist_is_narrow() -> None:
    assert set(DEFAULT_ALLOWLIST) == {"ls", "cat", "head", "tail", "wc"}
    for dangerous in ("rm", "sh", "bash", "mv", "python3", "curl"):
        assert dangerous not in DEFAULT_ALLOWLIST


def test_source_never_passes_shell_keyword() -> None:
    """用 AST 检查调用点，而不是 grep 文本（文档里会提到这个词）。"""
    source = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "reliable_agent"
        / "infrastructure"
        / "tools"
        / "command.py"
    )
    text = source.read_text(encoding="utf-8")
    tree = ast.parse(text)

    offenders = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and any(keyword.arg == "shell" for keyword in node.keywords)
    ]
    assert not offenders, "命令工具不允许使用 shell 语义"
    assert "create_subprocess_exec" in text
    assert "os.system" not in text


async def test_allowed_command_runs_in_workspace(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")

    result = await run({"argv": ["ls"]}, make_tool_context(tmp_path), _tool())

    assert result.status is ToolResultStatus.SUCCESS
    assert isinstance(result.output, dict)
    assert "a.txt" in result.output["output"]
    assert result.output["exit_code"] == 0


async def test_cwd_is_the_workspace(tmp_path: Path) -> None:
    expected = _real_path(tmp_path)

    result = await run({"argv": ["pwd"]}, make_tool_context(tmp_path), _tool(allowlist=["pwd"]))

    assert isinstance(result.output, dict)
    assert expected in result.output["output"]


@pytest.mark.parametrize("command", ["rm", "sh", "bash", "python3", "curl"])
async def test_command_not_in_allowlist_is_denied(tmp_path: Path, command: str) -> None:
    result = await run({"argv": [command, "-v"]}, make_tool_context(tmp_path), _tool())

    assert result.status is ToolResultStatus.ERROR
    assert result.error is not None
    assert result.error.code is ErrorCode.PERMISSION_DENIED
    assert command in result.error.message


@pytest.mark.parametrize(
    "argv",
    [
        ["cat", "/etc/passwd"],
        ["cat", "../../etc/passwd"],
        ["cat", "a\x00b"],
    ],
)
async def test_arguments_cannot_escape_the_workspace(tmp_path: Path, argv: list[str]) -> None:
    result = await run({"argv": argv}, make_tool_context(tmp_path), _tool())

    assert result.error is not None
    assert result.error.code is ErrorCode.PATH_OUT_OF_SCOPE


async def test_shell_metacharacters_are_literal(tmp_path: Path) -> None:
    """没有 shell，所以文件名里的 `;` 不会被解释成命令分隔符。"""
    name = "a;b.txt"
    (tmp_path / name).write_text("literal\n", encoding="utf-8")

    result = await run({"argv": ["cat", name]}, make_tool_context(tmp_path), _tool())

    assert result.status is ToolResultStatus.SUCCESS
    assert isinstance(result.output, dict)
    assert result.output["output"] == "literal\n"


async def test_nonzero_exit_is_execution_failed_with_output(tmp_path: Path) -> None:
    result = await run({"argv": ["cat", "missing.txt"]}, make_tool_context(tmp_path), _tool())

    assert result.status is ToolResultStatus.ERROR
    assert result.error is not None
    assert result.error.code is ErrorCode.EXECUTION_FAILED
    assert result.error.details["exit_code"] != 0
    assert result.error.details["output"]


async def test_output_is_truncated_at_limit(tmp_path: Path) -> None:
    from dataclasses import replace

    from reliable_agent.domain.context import ToolRuntimeConfig

    (tmp_path / "big.txt").write_text("x" * 5000, encoding="utf-8")
    ctx = make_tool_context(tmp_path)
    ctx = replace(ctx, config=ToolRuntimeConfig(default_timeout_seconds=5.0, max_output_bytes=500))

    result = await run({"argv": ["cat", "big.txt"]}, ctx, _tool())

    assert result.status is ToolResultStatus.SUCCESS
    assert result.truncated is True
    assert isinstance(result.output, dict)
    assert len(result.output["output"]) <= 500


async def test_only_allowlisted_env_vars_are_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SECRET_TOKEN", "should-not-leak")
    tool = _tool(allowlist=[PYTHON], env_allowlist=["PATH", "HOME"])
    code = "import os; print(sorted(os.environ))"

    result = await run({"argv": [PYTHON, "-c", code]}, make_tool_context(tmp_path), tool)

    assert isinstance(result.output, dict)
    assert "SECRET_TOKEN" not in result.output["output"]
    assert "PATH" in result.output["output"]


async def test_invalid_arguments_are_reported(tmp_path: Path) -> None:
    cases: tuple[dict[str, object], ...] = (
        {},
        {"argv": []},
        {"argv": ["ls"], "extra": 1},
        {"argv": "ls -la"},
    )
    for arguments in cases:
        result = await run(arguments, make_tool_context(tmp_path), _tool())
        assert result.error is not None
        assert result.error.code is ErrorCode.INVALID_ARGUMENTS


@pytest.mark.skipif(shutil.which("pgrep") is None, reason="需要 pgrep 来检查残留进程")
async def test_timeout_kills_the_whole_process_group(tmp_path: Path) -> None:
    marker = f"rar-t6-marker-{os.getpid()}"
    target = _SleeperUntilKilled(marker)
    tool = _tool(allowlist=[PYTHON])
    ctx = make_tool_context(tmp_path)

    result = await run({"argv": [PYTHON, "-c", target.code()], "timeout_seconds": 0.6}, ctx, tool)

    assert result.error is not None
    assert result.error.code is ErrorCode.TIMEOUT

    # 孙进程也不能活着：killpg 针对整个进程组。
    for _ in range(30):
        if not _process_matches(marker):
            break
        await asyncio.sleep(0.1)
    else:
        _kill_matches(marker)
        pytest.fail("超时后仍有残留进程，进程组未被清理")


def _process_matches(marker: str) -> bool:
    """是否有进程的完整命令行包含 marker（同步调用，跑在测试线程里可接受）。"""
    return subprocess.run(["pgrep", "-f", marker], capture_output=True, check=False).returncode == 0


def _kill_matches(marker: str) -> None:
    subprocess.run(["pkill", "-9", "-f", marker], check=False)


def _real_path(path: Path) -> str:
    return os.path.realpath(str(path))


@pytest.mark.skipif(shutil.which("pgrep") is None, reason="需要 pgrep 来检查残留进程")
async def test_external_cancellation_kills_the_process_group(tmp_path: Path) -> None:
    """外层取消（task.cancel / 基类超时）也必须清理进程组，而不只是自超时分支。"""
    marker = f"rar-t6-cancel-{os.getpid()}"
    target = _SleeperUntilKilled(marker)
    tool = _tool(allowlist=[PYTHON])
    ctx = make_tool_context(tmp_path)

    task = asyncio.create_task(tool.execute({"argv": [PYTHON, "-c", target.code()]}, ctx))
    await asyncio.sleep(0.3)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    for _ in range(30):
        if not _process_matches(marker):
            break
        await asyncio.sleep(0.1)
    else:
        _kill_matches(marker)
        pytest.fail("取消后仍有残留进程，进程组未被清理")
