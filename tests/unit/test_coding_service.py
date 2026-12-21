"""M5：AgentService 的 coding 工具装配、plan 模式、diff 与测试结果摘要。"""

from __future__ import annotations

import difflib
import shutil
from pathlib import Path

from reliable_agent.application.approvers import ScriptedApprover
from reliable_agent.application.services import AgentService
from reliable_agent.config import Settings
from reliable_agent.domain.messages import ToolCall
from reliable_agent.domain.state import RunLimits, RunTermination
from reliable_agent.infrastructure.providers.fake import FakeProvider, text_step, tool_step

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = REPO_ROOT / "examples" / "coding_repo"


def _settings(**overrides: object) -> Settings:
    data = Settings.from_env(environ={}).model_dump()
    data["policy"]["allowed_medium_tools"] = ["apply_patch", "run_tests"]
    data.update(overrides)
    return Settings.model_validate(data)


def test_coding_tools_are_gated_and_plan_mode_is_read_only() -> None:
    no_approval = AgentService(
        settings=Settings.from_env(environ={}),
        workspace=FIXTURE,
        provider=FakeProvider([]),
    )
    assert set(no_approval.tools.names()) == {"read_file", "search_text"}

    with_approver = AgentService(
        settings=Settings.from_env(environ={}),
        workspace=FIXTURE,
        provider=FakeProvider([]),
        approver=ScriptedApprover(),
    )
    assert {"apply_patch", "run_tests", "run_command"} <= set(with_approver.tools.names())

    plan_data = Settings.from_env(environ={}).model_dump()
    plan_data["coding"]["mode"] = "plan"
    plan = AgentService(
        settings=Settings.model_validate(plan_data),
        workspace=FIXTURE,
        provider=FakeProvider([]),
        approver=ScriptedApprover(),
    )
    assert set(plan.tools.names()) == {"read_file", "search_text"}


async def test_ask_applies_patch_runs_tests_and_reports_diff(tmp_path: Path) -> None:
    shutil.copytree(FIXTURE, tmp_path / "repo")
    workspace = tmp_path / "repo"
    old = (workspace / "calc.py").read_text(encoding="utf-8")
    new = old.replace("return a - b", "return a + b", 1)
    patch = (
        "\n".join(
            difflib.unified_diff(
                old.splitlines(),
                new.splitlines(),
                fromfile="a/calc.py",
                tofile="b/calc.py",
                lineterm="",
            )
        )
        + "\n"
    )
    provider = FakeProvider(
        [
            tool_step(ToolCall(id="call_patch", name="apply_patch", arguments={"patch": patch})),
            tool_step(
                ToolCall(
                    id="call_tests",
                    name="run_tests",
                    arguments={"targets": ["tests/test_add.py"]},
                )
            ),
            text_step("fixed"),
        ]
    )
    service = AgentService(settings=_settings(), workspace=workspace, provider=provider)

    result = await service.ask("fix add", limits=RunLimits(max_steps=5, deadline_seconds=60))

    assert result.termination is RunTermination.FINAL_ANSWER
    assert "return a + b" in (workspace / "calc.py").read_text(encoding="utf-8")
    diff = service.last_workspace_diff()
    assert "--- a/calc.py" in diff and "+    return a + b" in diff
    tests = service.last_test_results()
    assert len(tests) == 1
    assert tests[0]["passed"] is True
    assert tests[0]["exit_code"] == 0
    assert "passed" in str(tests[0]["output"])
