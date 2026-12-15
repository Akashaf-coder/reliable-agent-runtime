"""审批实现测试（ADR-0006 §2，M2-T4）。"""

from __future__ import annotations

import io

import pytest

from reliable_agent.application.approvers import InteractiveApprover
from reliable_agent.domain.approval import ApprovalDecision, ApprovalRequest
from reliable_agent.domain.digest import stable_digest
from reliable_agent.domain.risk import Risk, SideEffect


def _request() -> ApprovalRequest:
    return ApprovalRequest(
        approval_id="appr_1",
        conversation_id="conv_1",
        run_id="run_1",
        tool_call_id="call_1",
        tool_name="run_command",
        args_digest=stable_digest({"argv": ["ls"]}),
        risk=Risk.MEDIUM,
        side_effect=SideEffect.LOCAL_WRITE,
        preview='{"argv": ["ls"]}',
    )


@pytest.mark.parametrize("answer", ["y", "Y", " yes "])
async def test_approves_on_yes(answer: str) -> None:
    output = io.StringIO()
    approver = InteractiveApprover(output=output, input_fn=lambda _: answer)

    assert await approver.request(_request()) is ApprovalDecision.APPROVED


@pytest.mark.parametrize("answer", ["n", "", "maybe", "no"])
async def test_denies_on_anything_else(answer: str) -> None:
    output = io.StringIO()
    approver = InteractiveApprover(output=output, input_fn=lambda _: answer)

    assert await approver.request(_request()) is ApprovalDecision.DENIED


async def test_eof_is_denial() -> None:
    output = io.StringIO()

    def _eof(_: str) -> str:
        raise EOFError

    approver = InteractiveApprover(output=output, input_fn=_eof)

    assert await approver.request(_request()) is ApprovalDecision.DENIED


async def test_prompt_shows_tool_risk_preview_and_digest_prefix() -> None:
    output = io.StringIO()
    approver = InteractiveApprover(output=output, input_fn=lambda _: "n")

    await approver.request(_request())

    rendered = output.getvalue()
    assert "run_command" in rendered
    assert "medium" in rendered
    assert "local_write" in rendered
    assert '{"argv": ["ls"]}' in rendered
    assert "需要审批" in rendered
    assert "[y/N]" in rendered


async def test_prompt_is_written_before_reading_input() -> None:
    """先提示再读输入：否则用户会以为程序卡住了。"""
    output = io.StringIO()

    def _input_fn(_: str) -> str:
        assert "需要审批" in output.getvalue()
        assert "[y/N]" in output.getvalue()
        return "y"

    approver = InteractiveApprover(output=output, input_fn=_input_fn)

    assert await approver.request(_request()) is ApprovalDecision.APPROVED
