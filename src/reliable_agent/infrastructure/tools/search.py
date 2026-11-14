"""`search_text`：在读根内按字面子串搜索，支持 glob 过滤与结果上限。"""

from __future__ import annotations

import asyncio
import fnmatch
from pathlib import Path
from typing import ClassVar, cast

from pydantic import BaseModel, ConfigDict, Field

from reliable_agent.domain.context import ToolContext
from reliable_agent.domain.risk import Risk, SideEffect
from reliable_agent.infrastructure.tools.base import DeclaredTool, ToolOutcome
from reliable_agent.infrastructure.tools.paths import describe_path, iter_searchable_files

MAX_FILE_SCAN_BYTES = 2_000_000
MAX_LINE_CHARS = 240
CANCEL_CHECK_EVERY = 25


class SearchTextArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=200, description="要查找的字面子串")
    glob: str | None = Field(
        default=None,
        description="可选的文件名/相对路径通配过滤，例如 '*.py' 或 'src/**/test_*.py'",
    )
    max_results: int = Field(default=50, ge=1, le=500, description="返回匹配条数上限")
    case_sensitive: bool = Field(default=False, description="是否区分大小写")


class SearchTextTool(DeclaredTool):
    """按字面子串搜索，刻意不支持正则：避免灾难性回溯，也避免把 shell 语义带进工具。"""

    name = "search_text"
    description = (
        "在工作区内按字面子串搜索文本，可用 glob 限定文件、用 max_results 限制返回条数。"
        "结果为文件路径 + 行号 + 该行内容；达到上限时 limit_hit=true，请缩小 glob 或关键词。"
    )
    args_model: ClassVar[type[BaseModel]] = SearchTextArgs
    risk = Risk.LOW
    side_effect = SideEffect.NONE

    async def _run(self, args: BaseModel, ctx: ToolContext) -> ToolOutcome:
        params = cast(SearchTextArgs, args)
        files = await asyncio.to_thread(list, iter_searchable_files(ctx))

        needle = params.query if params.case_sensitive else params.query.lower()
        matches: list[dict[str, object]] = []
        files_scanned = 0
        limit_hit = False

        for index, path in enumerate(files):
            if index % CANCEL_CHECK_EVERY == 0:
                ctx.cancel_token.raise_if_set()
            if not self._glob_matches(path, params.glob, ctx):
                continue

            files_scanned += 1
            text = await asyncio.to_thread(self._read_text, path)
            if text is None:
                continue

            for line_number, line in enumerate(text.splitlines(), start=1):
                haystack = line if params.case_sensitive else line.lower()
                if needle not in haystack:
                    continue
                matches.append(
                    {
                        "path": describe_path(path, ctx),
                        "line": line_number,
                        "text": line[:MAX_LINE_CHARS],
                    }
                )
                if len(matches) >= params.max_results:
                    limit_hit = True
                    break
            if limit_hit:
                break

        metadata: dict[str, object] = {
            "files_scanned": files_scanned,
            "count": len(matches),
        }
        if limit_hit:
            metadata["limit_hit"] = True
            metadata["hint"] = "已达到 max_results 上限；请缩小 glob 或使用更具体的关键词"

        return ToolOutcome(
            output={
                "query": params.query,
                "glob": params.glob,
                "count": len(matches),
                "limit_hit": limit_hit,
                "files_scanned": files_scanned,
                "matches": matches,
            },
            truncated=False,  # 结果条数已由 max_results 约束，不属于"未知丢失"
            metadata=metadata,
        )

    @staticmethod
    def _glob_matches(path: Path, pattern: str | None, ctx: ToolContext) -> bool:
        if not pattern:
            return True
        relative = describe_path(path, ctx)
        return fnmatch.fnmatch(relative, pattern) or fnmatch.fnmatch(path.name, pattern)

    @staticmethod
    def _read_text(path: Path) -> str | None:
        """读取文本；二进制或不可读文件返回 None（搜索不该因单个坏文件失败）。"""
        try:
            with path.open("rb") as handle:
                raw = handle.read(MAX_FILE_SCAN_BYTES + 1)
        except OSError:
            return None
        if len(raw) > MAX_FILE_SCAN_BYTES or b"\x00" in raw[:4096]:
            return None
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
