"""稳定标识与 UTC 时间工具。

规范 §5 要求：所有持久化实体使用稳定、全局唯一的字符串 ID；所有时间使用带时区的
UTC ISO 8601 字符串。本模块是这两条规则的唯一实现，其他模块不得自行 `datetime.now()`。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

ISO_UTC_SUFFIX = "+00:00"


def utc_now() -> datetime:
    """返回带 UTC 时区的当前时间。"""
    return datetime.now(UTC)


def to_iso(moment: datetime) -> str:
    """把带时区的时间转成 UTC ISO 8601 字符串；拒绝 naive 时间。"""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("时间必须带时区，naive datetime 不被接受")
    return moment.astimezone(UTC).isoformat()


def parse_iso(value: str) -> datetime:
    """解析 ISO 8601 字符串并归一到 UTC；拒绝 naive 字符串。"""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"不是合法的 ISO 8601 时间: {value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"时间缺少时区信息: {value!r}")
    return parsed.astimezone(UTC)


def new_id(prefix: str) -> str:
    """生成 `prefix_<32 位十六进制>` 形式的全局唯一 ID。

    prefix 只允许 ASCII 字母、数字与下划线，避免 ID 在日志与路径中的解析歧义。
    """
    if not prefix or not all((char.isascii() and char.isalnum()) or char == "_" for char in prefix):
        raise ValueError(f"非法 ID 前缀: {prefix!r}")
    return f"{prefix}_{uuid.uuid4().hex}"
