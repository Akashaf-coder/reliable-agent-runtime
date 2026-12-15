"""`artifact:<sha256>` 引用的格式化与解析。

引用只允许小写十六进制，因此不可能携带路径分隔符或 `..`——引用本身不是文件路径。
"""

from __future__ import annotations

import re

from reliable_agent.domain.errors import DomainValidationError

ARTIFACT_REF_PREFIX = "artifact:"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def format_artifact_ref(digest: str) -> str:
    """把 64 位 sha256 十六进制摘要格式化成引用。"""
    if not _SHA256.fullmatch(digest):
        raise DomainValidationError(f"非法 artifact 摘要: {digest!r}")
    return f"{ARTIFACT_REF_PREFIX}{digest}"


def parse_artifact_ref(ref: str) -> str:
    """解析引用并返回摘要；非法引用抛 DomainValidationError（不是路径错误）。"""
    if not isinstance(ref, str) or not ref.startswith(ARTIFACT_REF_PREFIX):
        raise DomainValidationError(f"非法 artifact 引用: {ref!r}")
    digest = ref[len(ARTIFACT_REF_PREFIX) :]
    if not _SHA256.fullmatch(digest):
        raise DomainValidationError(f"非法 artifact 引用: {ref!r}")
    return digest
