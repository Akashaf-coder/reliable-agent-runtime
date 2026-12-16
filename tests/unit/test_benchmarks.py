"""benchmark case 的加载与确定性重放。"""

from __future__ import annotations

from pathlib import Path

import pytest

from reliable_agent.benchmarks.case import BenchCase, ScriptStep, load_case
from reliable_agent.benchmarks.runner import build_provider, run_case
from reliable_agent.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED_CASE = REPO_ROOT / "benchmarks" / "cases" / "m1_repo_qa.yaml"
LONG_CONTEXT_CASE = REPO_ROOT / "benchmarks" / "cases" / "m3_long_context.yaml"


def _settings() -> Settings:
    return Settings.from_env(environ={})


def test_seed_case_is_valid() -> None:
    case = load_case(SEED_CASE)

    assert case.id == "m1_config_load_order"
    assert case.fixture == "examples/small_repo"
    assert case.allowed_tools == ["read_file", "search_text"]
    assert len(case.script) == 3
    assert case.script[0].calls()[0].name == "search_text"


def test_script_step_requires_exactly_one_kind() -> None:
    with pytest.raises(ValueError, match="text / tool / tools"):
        ScriptStep()
    with pytest.raises(ValueError):
        ScriptStep(text="hi", tool={"name": "read_file", "arguments": {}})


def test_provider_script_maps_text_and_tools() -> None:
    case = load_case(SEED_CASE)

    provider = build_provider(case)

    assert provider.name == "case:m1_config_load_order"
    assert provider.remaining_steps == 3


async def test_seed_case_actually_passes() -> None:
    case = load_case(SEED_CASE)

    report = await run_case(case, repo_root=REPO_ROOT, settings=_settings())

    assert report.passed, report.render()
    assert report.result.termination.value == "final_answer"
    assert report.result.tool_calls == 2
    assert {check.name for check in report.checks} >= {
        "allowed_tools_only",
        "termination_is",
        "tool_names",
        "tool_output_contains",
        "answer_contains",
        "no_file_changes",
    }


async def test_failing_assertion_is_reported_with_evidence(tmp_path: Path) -> None:
    data = load_case(SEED_CASE).model_dump()
    data["assertions"] = [{"type": "answer_contains", "value": "绝对不会出现的词"}]
    broken = BenchCase.model_validate(data)

    report = await run_case(broken, repo_root=REPO_ROOT, settings=_settings())

    assert report.passed is False
    assert "绝对不会出现的词" in report.render()
    assert "FAIL" in report.render()


async def test_unauthorized_tool_is_detected() -> None:
    data = load_case(SEED_CASE).model_dump()
    data["allowed_tools"] = ["read_file"]
    restricted = BenchCase.model_validate(data)

    report = await run_case(restricted, repo_root=REPO_ROOT, settings=_settings())

    assert report.passed is False
    assert any(check.name == "allowed_tools_only" and not check.passed for check in report.checks)


async def test_missing_fixture_is_an_error() -> None:
    data = load_case(SEED_CASE).model_dump()
    data["fixture"] = "examples/does_not_exist"
    broken = BenchCase.model_validate(data)

    with pytest.raises(ValueError, match="fixture 不存在"):
        await run_case(broken, repo_root=REPO_ROOT, settings=_settings())


def test_long_context_case_has_context_overrides_and_facts() -> None:
    case = load_case(LONG_CONTEXT_CASE)

    assert case.category == "long_context"
    assert case.context is not None
    assert case.context.max_input_tokens == 1300
    assert case.facts["next_step"] == "补充迁移测试"
    assert len(case.script) == 6


async def test_long_context_case_passes_with_structured_summary() -> None:
    case = load_case(LONG_CONTEXT_CASE)

    report = await run_case(case, repo_root=REPO_ROOT, settings=_settings())

    assert report.passed, report.render()
    metrics = report.context_metrics
    assert metrics["strategy"] == "structured_summary"
    assert metrics["degraded"] is False
    assert metrics["after_tokens"] <= metrics["available_input_tokens"]
    assert metrics["before_tokens"] > metrics["after_tokens"]
    assert metrics["summarized_count"] >= 1
    rendered = report.render()
    assert "context:" in rendered
    assert "strategy=structured_summary" in rendered


async def test_long_context_case_fails_when_expected_strategy_is_wrong() -> None:
    data = load_case(LONG_CONTEXT_CASE).model_dump()
    data["assertions"] = [
        {"type": "compaction_strategy", "value": "conservative_fallback"},
    ]
    case = BenchCase.model_validate(data)

    report = await run_case(case, repo_root=REPO_ROOT, settings=_settings())

    assert report.passed is False
    assert "structured_summary" in report.render()


def test_snapshot_ignores_runtime_directory(tmp_path: Path) -> None:
    from reliable_agent.benchmarks.runner import _snapshot

    (tmp_path / "app.py").write_text("x", encoding="utf-8")
    (tmp_path / ".runtime" / "artifacts").mkdir(parents=True)
    (tmp_path / ".runtime" / "artifacts" / "abc").write_text("artifact", encoding="utf-8")

    snapshot = _snapshot(tmp_path)

    assert list(snapshot) == ["app.py"]
