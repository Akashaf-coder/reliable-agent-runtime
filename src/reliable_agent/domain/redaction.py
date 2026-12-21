"""事件属性脱敏与截断（M4-T7，ADR-0008 §6）。

原则：
- 只处理事件的 `attributes`（消息内容/工具输出原文本来就不进事件）；
- 递归遍历 Mapping/list/tuple 中的字符串值：先替换疑似密钥，再截断到上限；
- 敏感 key（api_key、password、token、authorization 等）的值直接替换为 `[REDACTED]`；
- 非字符串标量保持不变。

持久化边界（`SqlitePersistence._insert_events`）与 `RedactingEventSink` 都调用这里，
因此调用方无法通过自定义 EventSink 绕过脱敏写入数据库。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from reliable_agent.domain.events import RuntimeEvent

DEFAULT_MAX_STRING_LENGTH = 500
REDACTED = "[REDACTED]"

_SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "password",
        "passwd",
        "secret",
        "token",
        "access_token",
        "refresh_token",
        "authorization",
        "credential",
        "credentials",
    }
)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b(?:api[_-]?key|password|passwd|secret|token)\s*[:=]\s*[^\s,;}]+"),
)


def redact_text(text: str, *, max_string_length: int = DEFAULT_MAX_STRING_LENGTH) -> str:
    """替换疑似密钥，并把字符串截断到 `max_string_length` 字符以内。"""
    if max_string_length < 1:
        raise ValueError("max_string_length 必须大于 0")
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(REDACTED, text)
    if len(text) > max_string_length:
        if max_string_length == 1:
            return "…"
        return text[: max_string_length - 1] + "…"
    return text


def redact_value(value: Any, *, max_string_length: int = DEFAULT_MAX_STRING_LENGTH) -> Any:
    """递归脱敏任意映射/列表结构中的字符串值。"""
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if key_text.casefold() in _SENSITIVE_KEYS:
                result[key_text] = REDACTED
            else:
                result[key_text] = redact_value(item, max_string_length=max_string_length)
        return result
    if isinstance(value, (list, tuple)):
        return [redact_value(item, max_string_length=max_string_length) for item in value]
    if isinstance(value, str):
        return redact_text(value, max_string_length=max_string_length)
    return value


def redact_event(
    event: RuntimeEvent, *, max_string_length: int = DEFAULT_MAX_STRING_LENGTH
) -> RuntimeEvent:
    """返回 attributes 已脱敏/截断的新事件；其余字段（id/type/timestamp）不变。"""
    if max_string_length < 1:
        raise ValueError("max_string_length 必须大于 0")
    attributes = redact_value(event.attributes, max_string_length=max_string_length)
    if not isinstance(attributes, Mapping):
        attributes = {}
    return RuntimeEvent(
        event_id=event.event_id,
        event_type=event.event_type,
        timestamp=event.timestamp,
        conversation_id=event.conversation_id,
        run_id=event.run_id,
        step_id=event.step_id,
        tool_call_id=event.tool_call_id,
        model_request_id=event.model_request_id,
        status=event.status,
        duration_ms=event.duration_ms,
        error_code=event.error_code,
        attributes=attributes,
    )
