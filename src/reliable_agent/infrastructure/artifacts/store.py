"""`FileArtifactStore`：把 artifact 内容寻址写到磁盘（默认 `<workspace>/.runtime/artifacts/`）。

- 相同内容得到相同引用；重复写入是幂等的。
- 写入先落到同目录临时文件再 `os.replace`，避免读者看到半截文件。
- `get` 只接受 `artifact:<64 位小写十六进制>` 引用，因此没有路径穿越的入口。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
from pathlib import Path

from reliable_agent.domain.errors import ArtifactNotFoundError
from reliable_agent.infrastructure.artifacts.refs import (
    format_artifact_ref,
    parse_artifact_ref,
)


class FileArtifactStore:
    """内容寻址的文件系统 artifact 存储。"""

    __slots__ = ("_root",)

    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def root(self) -> Path:
        return self._root

    async def put(self, payload: bytes, *, media_type: str = "text/plain") -> str:
        """保存内容并返回引用。`media_type` 只用于调用方/manifest 记录，不参与寻址。"""
        if not isinstance(payload, (bytes, bytearray)):
            raise TypeError("payload 必须是 bytes")
        data = bytes(payload)
        digest = hashlib.sha256(data).hexdigest()
        ref = format_artifact_ref(digest)
        target = self._root / digest
        await asyncio.to_thread(self._write_atomic, target, data)
        return ref

    async def get(self, ref: str) -> bytes:
        digest = parse_artifact_ref(ref)
        target = self._root / digest
        try:
            return await asyncio.to_thread(target.read_bytes)
        except FileNotFoundError as exc:
            raise ArtifactNotFoundError(ref) from exc

    # ---- 内部 -------------------------------------------------------------

    @staticmethod
    def _write_atomic(target: Path, data: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            return
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, target)
        except BaseException:
            tmp = Path(tmp_name)
            if tmp.exists():
                tmp.unlink()
            raise
