"""项目指令加载器（M3-T3，ADR-0007 §3）。

只从 workspace 根的受信路径加载 `AGENTS.md`：

- 文件不存在 → 返回 None（没有项目指令是正常情况）；
- 路径解析后必须仍在 workspace 根内（拒绝指向外部的符号链接）；
- 超过大小上限 → 显式报错，不做静默截断（截断会悄悄改变指令语义）；
- 非 UTF-8 → 显式报错；
- 记录来源、sha256 与字节数，供 manifest 追溯。

嵌套 `AGENTS.md` 的优先级语义不在 M3 范围（见 ADR-0007 §3 与已知限制）。
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

from reliable_agent.domain.context_engine import ProjectInstructions
from reliable_agent.domain.errors import DomainValidationError, ProjectInstructionsError

DEFAULT_MAX_INSTRUCTIONS_BYTES = 64_000


class FileInstructionsLoader:
    """从 workspace 根加载 `AGENTS.md`。"""

    FILE_NAME = "AGENTS.md"

    def __init__(
        self, workspace_root: Path, *, max_bytes: int = DEFAULT_MAX_INSTRUCTIONS_BYTES
    ) -> None:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
            raise DomainValidationError("max_bytes 必须是正整数")
        self._workspace = workspace_root
        self._max_bytes = max_bytes

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    async def load(self) -> ProjectInstructions | None:
        return await asyncio.to_thread(self._load_sync)

    # ---- 内部 -------------------------------------------------------------

    def _load_sync(self) -> ProjectInstructions | None:
        root = self._workspace.resolve()
        candidate = root / self.FILE_NAME
        if not candidate.exists() and not candidate.is_symlink():
            return None

        resolved = candidate.resolve()
        if not _is_within(resolved, root):
            raise ProjectInstructionsError(f"{self.FILE_NAME} 指向工作区之外，拒绝加载")
        if not resolved.is_file():
            raise ProjectInstructionsError(f"{self.FILE_NAME} 不是普通文件")

        raw = resolved.read_bytes()
        if len(raw) > self._max_bytes:
            raise ProjectInstructionsError(
                f"{self.FILE_NAME} 超过大小上限（{len(raw)} > {self._max_bytes} 字节）"
            )
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProjectInstructionsError(f"{self.FILE_NAME} 不是 UTF-8 文本") from exc

        return ProjectInstructions(
            source=self.FILE_NAME,
            content=content,
            sha256=hashlib.sha256(raw).hexdigest(),
            size_bytes=len(raw),
        )


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True
