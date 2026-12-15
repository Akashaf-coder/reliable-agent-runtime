"""`InMemoryArtifactStore`：测试与短生命周期演示用的内容寻址实现。"""

from __future__ import annotations

import hashlib

from reliable_agent.domain.errors import ArtifactNotFoundError
from reliable_agent.infrastructure.artifacts.refs import (
    format_artifact_ref,
    parse_artifact_ref,
)


class InMemoryArtifactStore:
    """把内容留在内存里；行为与 `FileArtifactStore` 一致。"""

    __slots__ = ("_items",)

    def __init__(self) -> None:
        self._items: dict[str, bytes] = {}

    async def put(self, payload: bytes, *, media_type: str = "text/plain") -> str:
        data = bytes(payload)
        digest = hashlib.sha256(data).hexdigest()
        self._items[digest] = data
        return format_artifact_ref(digest)

    async def get(self, ref: str) -> bytes:
        digest = parse_artifact_ref(ref)
        try:
            return self._items[digest]
        except KeyError as exc:
            raise ArtifactNotFoundError(ref) from exc
