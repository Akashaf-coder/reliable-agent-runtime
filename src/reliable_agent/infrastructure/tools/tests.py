"""`run_tests`：在 workspace 执行配置的测试命令（M5，ADR-0009）。"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar, cast

from pydantic import BaseModel, ConfigDict, Field

from reliable_agent.domain.context import ToolContext
from reliable_agent.domain.errors import ErrorCode, ToolError
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.tools import ToolFailure, ToolResultStatus
from reliable_agent.infrastructure.tools.base import DeclaredTool, ToolOutcome
from reliable_agent.infrastructure.tools.command import RunCommandTool
from reliable_agent.infrastructure.tools.paths import is_within

DEFAULT_TEST_COMMAND: tuple[str, ...] = (sys.executable, "-m", "pytest", "-q")


class RunTestsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    targets: list[str] = Field(
        default_factory=list,
        max_length=16,
        description="可选测试文件/节点相对路径列表（如 tests/test_calc.py）；空列表 = 运行全部测试",
    )
    timeout_seconds: float | None = Field(
        default=None, gt=0, le=120, description="可选超时秒数；默认取运行时配置"
    )


class RunTestsTool(DeclaredTool):
    name = "run_tests"
    description = (
        "在当前工作区运行项目测试（默认 pytest -q，可通过 [coding] test_command 配置）。"
        "可指定相对测试路径；返回退出码与合并输出。测试失败会返回 execution_failed "
        "及输出，供你定位并修复；不会自动无限重试。"
    )
    args_model: ClassVar[type[BaseModel]] = RunTestsArgs
    risk = Risk.MEDIUM
    side_effect = SideEffect.LOCAL_WRITE

    def __init__(self, *, command: Sequence[str] = DEFAULT_TEST_COMMAND) -> None:
        super().__init__()
        commands = tuple(str(item) for item in command)
        if not commands or any(not item for item in commands):
            raise ValueError("test_command 必须是非空参数数组")
        self._command = commands
        self._inner = RunCommandTool(allowlist=[Path(commands[0]).name])

    @property
    def command(self) -> tuple[str, ...]:
        return self._command

    async def _run(self, args: BaseModel, ctx: ToolContext) -> ToolOutcome:
        params = cast(RunTestsArgs, args)
        targets = [self._validate_target(target, ctx) for target in params.targets]
        argv = [*self._command, *targets]
        result = await self._inner.execute(
            {"argv": argv, "timeout_seconds": params.timeout_seconds}, ctx
        )
        if result.status is ToolResultStatus.SUCCESS:
            data = result.output if isinstance(result.output, dict) else {}
            output_text = str(data.get("output", ""))
            return ToolOutcome(
                output={
                    "command": argv,
                    "exit_code": int(data.get("exit_code", 0)),
                    "output": output_text,
                    "truncated": bool(data.get("truncated", result.truncated)),
                    "duration_ms": data.get("duration_ms"),
                },
                truncated=result.truncated,
                metadata={"exit_code": int(data.get("exit_code", 0))},
            )
        if result.error is not None:
            raise ToolFailure(result.error)
        raise ToolFailure(ToolError.of(ErrorCode.EXECUTION_FAILED, "测试命令失败"))

    @staticmethod
    def _validate_target(raw: str, ctx: ToolContext) -> str:
        if not raw.strip() or "\x00" in raw:
            raise ToolFailure(
                ToolError.of(ErrorCode.INVALID_ARGUMENTS, "测试目标必须是非空相对路径")
            )
        candidate = Path(raw)
        if candidate.is_absolute() or ".." in candidate.parts:
            raise ToolFailure(
                ToolError.of(
                    ErrorCode.PATH_OUT_OF_SCOPE,
                    f"测试目标必须是 workspace 内相对路径：{raw}",
                    details={"target": raw},
                )
            )
        resolved = (ctx.workspace_root / candidate).resolve(strict=False)
        if not is_within(resolved, ctx.workspace_root.resolve()):
            raise ToolFailure(
                ToolError.of(
                    ErrorCode.PATH_OUT_OF_SCOPE,
                    f"测试目标越界：{raw}",
                    details={"target": raw},
                )
            )
        return raw
