"""审批的几种实现（ADR-0006 §2）。

- `InteractiveApprover`：给 CLI 用，展示工具名、风险与参数预览，等 `y/N`。
  任何非 `y`/`yes` 的回答（包括空输入与 EOF）都按**拒绝**处理。
- `DenyAllApprover`：非交互环境的默认值：宁可不执行，也不静默放行。
- `ScriptedApprover`：按剧本回答（测试、benchmark、脚本化演示用）。
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable, Sequence
from typing import TextIO

from reliable_agent.domain.approval import ApprovalDecision, ApprovalRequest


class DenyAllApprover:
    """一律拒绝。非交互环境的默认值：宁可不执行，也不静默放行。"""

    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision.DENIED


class ScriptedApprover:
    """按预设序列回答；序列用尽后返回 `default`。

    `delay_seconds` 用于验证等待超时；`requests` 保留每次请示，便于断言顺序与内容。
    """

    def __init__(
        self,
        decisions: Sequence[ApprovalDecision] | None = None,
        *,
        default: ApprovalDecision = ApprovalDecision.DENIED,
        delay_seconds: float = 0.0,
    ) -> None:
        self._decisions = list(decisions or [])
        self._default = default
        self._delay = delay_seconds
        self.requests: list[ApprovalRequest] = []

    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        self.requests.append(request)
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._decisions:
            return self._decisions.pop(0)
        return self._default


class InteractiveApprover:
    """命令行交互式审批。

    提示写到 `output`（默认 stderr），所以在管道里输出答案时不会和提示混在一起。
    输入在后台线程里读，避免阻塞事件循环；被取消时直接返回拒绝（循环会把 run 落为 CANCELLED）。
    """

    def __init__(
        self,
        *,
        output: TextIO | None = None,
        input_fn: Callable[[str], str] | None = None,
    ) -> None:
        self._output: TextIO = output if output is not None else sys.stderr
        self._input_fn: Callable[[str], str] = input_fn if input_fn is not None else input

    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        self._print_request(request)
        try:
            answer = await asyncio.to_thread(self._input_fn, "")
        except (EOFError, KeyboardInterrupt):
            return ApprovalDecision.DENIED
        return (
            ApprovalDecision.APPROVED
            if answer.strip().lower() in ("y", "yes")
            else ApprovalDecision.DENIED
        )

    def _print_request(self, request: ApprovalRequest) -> None:
        _write(
            self._output,
            "\n[需要审批] "
            f"工具 {request.tool_name}  风险 {request.risk.value}  "
            f"副作用 {request.side_effect.value}\n"
            f"  参数预览: {request.preview}\n"
            f"  参数摘要: {request.digest_prefix}…\n",
        )
        _write(self._output, "批准执行？[y/N]: ")


def _write(stream: TextIO, text: str) -> None:
    stream.write(text)
    stream.flush()
