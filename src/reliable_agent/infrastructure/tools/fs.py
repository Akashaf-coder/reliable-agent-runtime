"""`read_file`：读取读根内的 UTF-8 文本文件，可按行范围截取。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import ClassVar, Self, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from reliable_agent.domain.context import ToolContext
from reliable_agent.domain.errors import ErrorCode, ToolError
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.domain.tools import ToolFailure
from reliable_agent.infrastructure.tools.base import DeclaredTool, ToolOutcome, truncate_utf8
from reliable_agent.infrastructure.tools.paths import describe_path, resolve_read_path

# 单次最多进入内存的字节数；更大的文件先截断再解析，避免一个大文件拖垮进程。
MAX_SCAN_BYTES = 4_000_000


class ReadFileArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        min_length=1,
        description="文件路径；相对工作区，或位于读根内的绝对路径",
    )
    start_line: int | None = Field(
        default=None, ge=1, description="起始行号（含），从 1 开始；省略表示从头"
    )
    end_line: int | None = Field(
        default=None, ge=1, description="结束行号（含）；省略表示到文件末尾"
    )

    @model_validator(mode="after")
    def _check_range(self) -> Self:
        if self.start_line and self.end_line and self.end_line < self.start_line:
            raise ValueError("end_line 不能小于 start_line")
        return self


class ReadFileTool(DeclaredTool):
    """读取文本文件。只读、无副作用，因此 M1 策略可自动放行。"""

    name = "read_file"
    description = (
        "读取工作区内的 UTF-8 文本文件，可指定起始与结束行号。"
        "返回内容与总行数；超过输出上限时结果会被截断并标记 truncated=true。"
    )
    args_model: ClassVar[type[BaseModel]] = ReadFileArgs
    risk = Risk.LOW
    side_effect = SideEffect.NONE

    async def _run(self, args: BaseModel, ctx: ToolContext) -> ToolOutcome:
        params = cast(ReadFileArgs, args)
        path = resolve_read_path(params.path, ctx)

        if not path.is_file():
            raise ToolFailure(
                ToolError.of(ErrorCode.EXECUTION_FAILED, f"不是普通文件：{params.path}")
            )

        raw, scan_truncated = await asyncio.to_thread(self._read_bytes, path)

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ToolFailure(
                ToolError.of(
                    ErrorCode.EXECUTION_FAILED,
                    "不是 UTF-8 文本文件，无法按行读取",
                    details={"byte_offset": exc.start},
                )
            ) from exc

        lines = text.splitlines()
        total_lines = len(lines)
        start = params.start_line or 1
        end = params.end_line or total_lines
        end = min(end, total_lines)
        selected = lines[start - 1 : end] if total_lines else []
        content, output_truncated = truncate_utf8("\n".join(selected), ctx.config.max_output_bytes)

        truncated = scan_truncated or output_truncated
        metadata: dict[str, object] = {
            "total_lines": total_lines,
            "lines_returned": len(selected),
        }
        if truncated:
            metadata["output_too_large"] = True
            metadata["hint"] = "结果已截断；请用 start_line/end_line 缩小范围"

        return ToolOutcome(
            output={
                "path": describe_path(path, ctx),
                "start_line": start,
                "end_line": start + len(selected) - 1 if selected else 0,
                "total_lines": total_lines,
                "truncated": truncated,
                "content": content,
            },
            truncated=truncated,
            metadata=metadata,
        )

    @staticmethod
    def _read_bytes(path: Path) -> tuple[bytes, bool]:
        with path.open("rb") as handle:
            raw = handle.read(MAX_SCAN_BYTES + 1)
        if len(raw) > MAX_SCAN_BYTES:
            return raw[:MAX_SCAN_BYTES], True
        return raw, False
