"""审批领域类型（ADR-0006 §1–§3）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from reliable_agent.domain.approval import (
    MAX_PREVIEW_CHARS,
    Approval,
    ApprovalDecision,
    ApprovalRequest,
)
from reliable_agent.domain.context import ToolContext
from reliable_agent.domain.digest import stable_digest
from reliable_agent.domain.errors import DomainValidationError
from reliable_agent.domain.protocols import ApprovalProvider
from reliable_agent.domain.risk import Risk, SideEffect
from tests.factories import make_tool_context

DIGEST = stable_digest({"argv": ["ls"]})


def make_request(**overrides: Any) -> ApprovalRequest:
    data: dict[str, Any] = {
        "approval_id": "appr_1",
        "conversation_id": "conv_1",
        "run_id": "run_1",
        "tool_call_id": "call_1",
        "tool_name": "run_command",
        "args_digest": DIGEST,
        "risk": Risk.MEDIUM,
        "side_effect": SideEffect.LOCAL_WRITE,
        "preview": '{"argv": ["ls"]}',
        "scope": "once",
        "timeout_seconds": 300.0,
    }
    data.update(overrides)
    return ApprovalRequest(**data)


# ---- ApprovalRequest ------------------------------------------------------


def test_request_exposes_digest_prefix_for_audit() -> None:
    request = make_request()

    assert request.digest_prefix == DIGEST[:12]
    assert len(request.digest_prefix) == 12


def test_high_risk_request_is_flagged_dangerous() -> None:
    assert make_request(risk=Risk.HIGH).is_dangerous is True
    assert make_request(risk=Risk.CRITICAL).is_dangerous is True
    assert make_request(risk=Risk.MEDIUM).is_dangerous is False


@pytest.mark.parametrize(
    "field",
    ["approval_id", "conversation_id", "run_id", "tool_call_id", "tool_name", "scope"],
)
def test_request_rejects_empty_identifiers(field: str) -> None:
    with pytest.raises(DomainValidationError, match=field):
        make_request(**{field: ""})


@pytest.mark.parametrize("digest", ["", "deadbeef", "z" * 64])
def test_request_rejects_bad_digest(digest: str) -> None:
    with pytest.raises(DomainValidationError, match="args_digest"):
        make_request(args_digest=digest)


def test_request_rejects_empty_preview() -> None:
    with pytest.raises(DomainValidationError, match="preview"):
        make_request(preview="")


def test_request_rejects_oversized_preview() -> None:
    with pytest.raises(DomainValidationError, match="preview"):
        make_request(preview="x" * (MAX_PREVIEW_CHARS + 1))


def test_request_accepts_maximum_preview() -> None:
    assert make_request(preview="x" * MAX_PREVIEW_CHARS).preview


def test_request_rejects_non_positive_timeout() -> None:
    with pytest.raises(DomainValidationError, match="timeout_seconds"):
        make_request(timeout_seconds=0)


@pytest.mark.parametrize(("field", "value"), [("risk", "medium"), ("side_effect", "none")])
def test_request_rejects_string_enums(field: str, value: str) -> None:
    with pytest.raises(DomainValidationError):
        make_request(**{field: value})


def test_request_is_frozen() -> None:
    request = make_request()
    with pytest.raises((AttributeError, TypeError)):
        request.tool_name = "rm"  # type: ignore[misc]


# ---- Approval（从 context 迁移而来） --------------------------------------


def test_approval_is_importable_from_domain_package() -> None:
    from reliable_agent.domain import Approval as ExportedApproval

    assert ExportedApproval is Approval


def test_approval_rejects_bad_digest() -> None:
    with pytest.raises(DomainValidationError, match="args_digest"):
        Approval(
            approval_id="appr_1",
            run_id="run_1",
            tool_call_id="call_1",
            args_digest="nope",
            scope="once",
            granted_at="2026-11-19T00:00:00+00:00",
        )


def test_decision_values() -> None:
    assert [decision.value for decision in ApprovalDecision] == ["approved", "denied"]


# ---- ApprovalProvider Protocol -------------------------------------------


class _Approver:
    def __init__(self, decision: ApprovalDecision) -> None:
        self.decision = decision
        self.seen: list[ApprovalRequest] = []

    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        self.seen.append(request)
        return self.decision


def test_approver_satisfies_protocol() -> None:
    assert isinstance(_Approver(ApprovalDecision.APPROVED), ApprovalProvider)


# ---- ToolContext.approvals ------------------------------------------------


def test_tool_context_defaults_to_no_approvals(tmp_path: Path) -> None:
    assert make_tool_context(tmp_path).approvals == ()


def test_tool_context_carries_approvals(tmp_path: Path) -> None:
    approval = Approval(
        approval_id="appr_1",
        run_id="run_test",
        tool_call_id="call_test",
        args_digest=stable_digest({"path": "a.py"}),
        scope="once",
        granted_at="2026-11-19T00:00:00+00:00",
    )
    ctx = make_tool_context(tmp_path)
    with_approvals = ToolContext(
        run_id=ctx.run_id,
        conversation_id=ctx.conversation_id,
        step=ctx.step,
        tool_call_id=ctx.tool_call_id,
        workspace_root=ctx.workspace_root,
        read_roots=ctx.read_roots,
        write_roots=ctx.write_roots,
        cancel_token=ctx.cancel_token,
        config=ctx.config,
        approvals=(approval,),
    )

    assert with_approvals.approvals == (approval,)


def test_tool_context_rejects_non_approval_entries(tmp_path: Path) -> None:
    ctx = make_tool_context(tmp_path)
    with pytest.raises(DomainValidationError, match="approvals"):
        ToolContext(
            run_id=ctx.run_id,
            conversation_id=ctx.conversation_id,
            step=ctx.step,
            tool_call_id=ctx.tool_call_id,
            workspace_root=ctx.workspace_root,
            read_roots=ctx.read_roots,
            write_roots=ctx.write_roots,
            cancel_token=ctx.cancel_token,
            config=ctx.config,
            approvals=("not-an-approval",),  # type: ignore[arg-type]
        )
