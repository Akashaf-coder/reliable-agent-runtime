"""M5：三类 coding benchmark（bug fix / small feature / refactor）与真实 diff 报告。"""

from __future__ import annotations

from pathlib import Path

import pytest

from reliable_agent.benchmarks.case import load_case
from reliable_agent.benchmarks.runner import run_case
from reliable_agent.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
CASES = [
    "m5_bug_fix_add.yaml",
    "m5_small_feature_slugify.yaml",
    "m5_refactor_summarize.yaml",
]


@pytest.mark.parametrize("filename", CASES)
async def test_coding_case_passes_with_real_diff(filename: str) -> None:
    case = load_case(REPO_ROOT / "benchmarks" / "cases" / filename)

    report = await run_case(case, repo_root=REPO_ROOT, settings=Settings.from_env(environ={}))

    assert report.passed, report.render()
    assert case.category == "coding"
    assert "apply_patch" in case.allowed_medium_tools
    assert "run_tests" in case.allowed_medium_tools
    assert report.workspace_diff
    assert "--- a/calc.py" in report.workspace_diff
    assert "file_contains" in {check.name for check in report.checks}
    assert "terminal" not in report.workspace_diff.lower()
