"""确定性结构化摘要器（M3-T5，ADR-0007 §5）。

只从**已发生的事实**提取：消息、`state.facts`、工具调用的参数、工具结果的状态/错误。
没有信息的字段保持空，不编造。

`version = "structured-v1"` 会写进摘要消息的 metadata 与 manifest。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from reliable_agent.domain.context_engine import SummaryFields
from reliable_agent.domain.messages import Message
from reliable_agent.domain.state import ConversationState

# 已知会产生文件修改的工具名（M5 之前可能为空；出现时从参数的 path 提取）。
WRITE_TOOLS: frozenset[str] = frozenset({"write_file", "apply_patch", "edit_file"})

MAX_ITEMS = 10
MAX_ITEM_CHARS = 300
MAX_GOAL_CHARS = 500


class DeterministicSummarizer:
    """`structured-v1`：从消息与 facts 中确定性提取摘要字段。"""

    version = "structured-v1"

    async def summarize(
        self, state: ConversationState, messages: Sequence[Message]
    ) -> SummaryFields:
        goal = ""
        for message in messages:
            if message.role == "user" and message.content.strip():
                goal = message.content.strip()
        if not goal:
            fact_goal = state.facts.get("goal")
            if isinstance(fact_goal, str):
                goal = fact_goal

        completed: list[str] = []
        files_changed: list[str] = _fact_list(state, "files_changed")
        for message in messages:
            if (
                message.role == "assistant"
                and message.content.strip()
                and message.metadata.get("kind") != "compaction_summary"
            ):
                completed.append(message.content.strip())
            if message.role == "assistant":
                for call in _tool_calls(message):
                    name = call.get("name")
                    arguments = call.get("arguments")
                    if name in WRITE_TOOLS and isinstance(arguments, Mapping):
                        path = arguments.get("path")
                        if isinstance(path, str) and path:
                            files_changed.append(path)

        decisions = _fact_list(state, "decisions")
        open_issues = _fact_list(state, "open_issues")

        failed_attempts: list[str] = []
        for message in messages:
            if message.role != "tool":
                continue
            status = _tool_status(message)
            if status is not None and status != "success":
                detail = _tool_error_detail(message) or status
                failed_attempts.append(detail)

        next_step = ""
        fact_next = state.facts.get("next_step")
        if isinstance(fact_next, str):
            next_step = fact_next

        pending: list[str] = []
        calls = [
            call
            for message in messages
            if message.role == "assistant"
            for call in _tool_calls(message)
        ]
        resolved = {
            message.tool_call_id
            for message in messages
            if message.role == "tool" and message.tool_call_id
        }
        for call in calls:
            call_id = call.get("id")
            name = call.get("name")
            if isinstance(call_id, str) and call_id and call_id not in resolved:
                pending.append(f"{name or '?'}:{call_id}")
        if state.pending_approval:
            pending.append(f"approval:{state.pending_approval}")

        return SummaryFields(
            goal=_clip(goal, MAX_GOAL_CHARS),
            completed=tuple(_clip_items(completed)),
            files_changed=tuple(_clip_items(files_changed)),
            decisions=tuple(_clip_items(decisions)),
            open_issues=tuple(_clip_items(open_issues)),
            failed_attempts=tuple(_clip_items(failed_attempts)),
            next_step=_clip(next_step, MAX_GOAL_CHARS),
            pending_calls=tuple(_clip_items(pending)),
        )


def render_summary(fields: SummaryFields, version: str) -> str:
    """把结构化摘要渲染成可读的 system 消息文本（确定性，同输入同输出）。"""
    lines = [f"[会话摘要 · {version}]"]
    lines.append(f"目标: {fields.goal or '（无）'}")
    lines.append(f"下一步: {fields.next_step or '（无）'}")
    for title, items in (
        ("已完成", fields.completed),
        ("文件修改", fields.files_changed),
        ("决策", fields.decisions),
        ("未解决", fields.open_issues),
        ("失败尝试", fields.failed_attempts),
        ("待处理调用/审批", fields.pending_calls),
    ):
        if items:
            lines.append(f"{title}:")
            lines.extend(f"- {item}" for item in items)
        else:
            lines.append(f"{title}: （无）")
    return "\n".join(lines)


# ---- 内部工具 -------------------------------------------------------------


def _fact_list(state: ConversationState, key: str) -> list[str]:
    value = state.facts.get(key)
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, str)]
    return []


def _tool_calls(message: Message) -> list[Mapping[str, Any]]:
    raw = message.metadata.get("tool_calls")
    if not isinstance(raw, list):
        return []
    return [call for call in raw if isinstance(call, Mapping)]


def _tool_status(message: Message) -> str | None:
    payload = _tool_payload(message)
    if payload is not None:
        payload_status = payload.get("status")
        if isinstance(payload_status, str):
            return payload_status
    status = message.metadata.get("status")
    return status if isinstance(status, str) else None


def _tool_error_detail(message: Message) -> str:
    payload = _tool_payload(message)
    if payload is not None:
        error = payload.get("error")
        if isinstance(error, Mapping):
            code = error.get("code")
            detail = error.get("message")
            if isinstance(code, str) and isinstance(detail, str):
                return f"{code}: {detail}"
            if isinstance(detail, str):
                return detail
    return ""


def _tool_payload(message: Message) -> Mapping[str, Any] | None:
    try:
        parsed = json.loads(message.content)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, Mapping) else None


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _clip_items(items: Sequence[str]) -> list[str]:
    clipped = [_clip(item, MAX_ITEM_CHARS) for item in items if item]
    # 保留最近的项目（末尾），避免旧内容把新结论挤掉。
    return clipped[-MAX_ITEMS:]
