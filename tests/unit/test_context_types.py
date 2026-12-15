"""上下文预算、PreparedContext 与 token 估算器（ADR-0007 §1，M3-T1）。"""

from __future__ import annotations

import pytest

from reliable_agent.application.token_estimator import (
    HeuristicTokenEstimator,
    estimator_manifest,
)
from reliable_agent.domain.context_engine import (
    PER_MESSAGE_OVERHEAD,
    ContextBudget,
    ContextEngine,
    PreparedContext,
    TokenEstimator,
)
from reliable_agent.domain.errors import DomainValidationError
from tests.factories import make_message

# ---- ContextBudget --------------------------------------------------------


def test_available_budget_formula() -> None:
    budget = ContextBudget(
        max_input_tokens=1000, reserved_output_tokens=200, safety_margin_tokens=100
    )

    assert budget.available_input_tokens == 700


def test_budget_rejects_zero_max() -> None:
    with pytest.raises(DomainValidationError, match="max_input_tokens"):
        ContextBudget(max_input_tokens=0, reserved_output_tokens=0, safety_margin_tokens=0)


def test_budget_rejects_non_positive_available() -> None:
    with pytest.raises(DomainValidationError, match="可用输入预算"):
        ContextBudget(max_input_tokens=100, reserved_output_tokens=60, safety_margin_tokens=40)


def test_budget_rejects_negative_parts() -> None:
    with pytest.raises(DomainValidationError):
        ContextBudget(max_input_tokens=100, reserved_output_tokens=-1, safety_margin_tokens=0)


@pytest.mark.parametrize(
    "value",
    ["1000", True, 1000.0],
)
def test_budget_rejects_non_int(value: object) -> None:
    with pytest.raises(DomainValidationError):
        ContextBudget(
            max_input_tokens=value,  # type: ignore[arg-type]
            reserved_output_tokens=0,
            safety_margin_tokens=0,
        )


# ---- PreparedContext ------------------------------------------------------


def test_prepared_context_normalizes_messages() -> None:
    messages = [make_message(), make_message()]
    prepared = PreparedContext(messages=messages, estimated_tokens=10, compaction_applied=False)

    assert isinstance(prepared.messages, tuple)
    assert len(prepared.messages) == 2


def test_prepared_context_manifest_is_frozen() -> None:
    payload = {"estimator": "heuristic-v1"}
    prepared = PreparedContext(
        messages=[], estimated_tokens=0, compaction_applied=False, manifest=payload
    )

    with pytest.raises(TypeError):
        prepared.manifest["estimator"] = "x"  # type: ignore[index]
    assert payload == {"estimator": "heuristic-v1"}


def test_prepared_context_rejects_bad_values() -> None:
    with pytest.raises(DomainValidationError):
        PreparedContext(messages=["not-a-message"], estimated_tokens=0, compaction_applied=False)  # type: ignore[list-item]
    with pytest.raises(DomainValidationError):
        PreparedContext(messages=[], estimated_tokens=-1, compaction_applied=False)
    with pytest.raises(DomainValidationError):
        PreparedContext(
            messages=[],
            estimated_tokens=0,
            compaction_applied=False,
            manifest=["x"],  # type: ignore[arg-type]
        )


# ---- HeuristicTokenEstimator ---------------------------------------------


def test_estimator_satisfies_protocol() -> None:
    assert isinstance(HeuristicTokenEstimator(), TokenEstimator)


def test_estimator_version_and_estimate_flag() -> None:
    estimator = HeuristicTokenEstimator()

    assert estimator.version == "heuristic-v1"
    assert estimator.is_estimate is True
    assert estimator_manifest(estimator) == {
        "estimator": "heuristic-v1",
        "is_estimate": True,
    }


def test_empty_text_is_zero() -> None:
    assert HeuristicTokenEstimator().estimate("") == 0


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("hello", 2),  # ceil(5/4)=2
        ("hello world", 3),  # ceil(11/4)=3
        ("你好", 2),  # ceil(2/1.5)=2
        ("你好世界", 3),  # ceil(4/1.5)=3
        ("hello你好", 3),  # ceil(5/4 + 2/1.5)=ceil(2.583)=3
    ],
)
def test_estimator_formula(text: str, expected: int) -> None:
    assert HeuristicTokenEstimator().estimate(text) == expected


def test_estimator_is_monotonic() -> None:
    estimator = HeuristicTokenEstimator()
    short = "a" * 10
    long = "a" * 100

    assert estimator.estimate(long) >= estimator.estimate(short)
    assert estimator.estimate("a" * 5 + "x") >= estimator.estimate("a" * 5)


def test_estimator_counts_message_overhead() -> None:
    estimator = HeuristicTokenEstimator()
    messages = [make_message(content="hi"), make_message(content="hi")]

    assert estimator.estimate_messages(messages) == (
        estimator.estimate("hi") * 2 + PER_MESSAGE_OVERHEAD * 2
    )


def test_estimator_rejects_bad_divisors() -> None:
    with pytest.raises(ValueError):
        HeuristicTokenEstimator(ascii_divisor=0)
    with pytest.raises(ValueError):
        HeuristicTokenEstimator(other_divisor=-1)


# ---- Protocol -------------------------------------------------------------


def test_context_engine_protocol_is_checkable() -> None:
    class _Engine:
        async def prepare(self, state: object, budget: ContextBudget) -> PreparedContext:
            return PreparedContext(messages=[], estimated_tokens=0, compaction_applied=False)

    assert isinstance(_Engine(), ContextEngine)
