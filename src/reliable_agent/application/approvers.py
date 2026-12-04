"""审批流程里可复用的几个实现（ADR-0006 §2）。

`InteractiveApprover` 属于 CLI 层（T4）；这里只放与界面无关的两件：
默认拒绝，以及按剧本回答（测试、benchmark、脚本化演示用）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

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
