"""审批绑定所需的稳定摘要。

规范 §6.6 要求用户批准绑定 `run_id + tool_call_id + 参数摘要 + 作用域`，参数改变则
批准失效。摘要必须是稳定且与键序无关的，因此这里规定唯一的规范化序列化方式。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from reliable_agent.domain.errors import DomainValidationError


def _fallback(value: Any) -> Any:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=str)
    if isinstance(value, tuple):
        return list(value)
    raise TypeError(f"不可序列化的参数值: {type(value).__name__}")


def canonical_json(payload: Any) -> str:
    """生成键序稳定、空白最小化的 JSON 文本。"""
    try:
        return json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
            default=_fallback,
        )
    except (TypeError, ValueError) as exc:
        raise DomainValidationError(f"参数不可规范化序列化: {exc}") from exc


def stable_digest(payload: Any) -> str:
    """返回 64 位十六进制 sha256 摘要。"""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def is_sha256_hex(value: str) -> bool:
    """判断字符串是否是 sha256 十六进制摘要。"""
    return len(value) == 64 and all(char in "0123456789abcdef" for char in value)
