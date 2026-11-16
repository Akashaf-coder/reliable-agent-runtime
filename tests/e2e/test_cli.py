"""CLI 端到端：`rar ask` 与 `rar run --fixture` 的退出码与输出。"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from reliable_agent.application.event_sinks import InMemoryEventSink
from reliable_agent.application.services import AgentService
from reliable_agent.config import Settings
from reliable_agent.infrastructure.providers.fake import (
    FakeProvider,
    FaultKind,
    fault_step,
    text_step,
)
from reliable_agent.interfaces import cli

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = REPO_ROOT / "examples" / "small_repo"
SEED_CASE = REPO_ROOT / "benchmarks" / "cases" / "m1_repo_qa.yaml"

runner = CliRunner()


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "RAR_PROVIDER_API_KEY",
        "RAR_PROVIDER_BASE_URL",
        "RAR_PROVIDER_MODEL",
        "RAR_MAX_STEPS",
        "RAR_DEADLINE_SECONDS",
        "RAR_MAX_TOOL_CALLS",
        "RAR_MAX_OUTPUT_BYTES",
    ):
        monkeypatch.delenv(key, raising=False)


def _inject(provider: FakeProvider) -> None:
    def factory(settings: Settings, workspace: Path, events: InMemoryEventSink) -> AgentService:
        return AgentService(
            settings=settings, workspace=workspace, provider=provider, events=events
        )

    cli._service = factory


def _restore() -> None:
    import importlib

    importlib.reload(cli)


def test_ask_prints_answer_and_exits_zero() -> None:
    _inject(FakeProvider([text_step("配置顺序是 默认值 → config.toml → 环境变量")]))

    result = runner.invoke(cli.app, ["ask", "配置顺序？", "-w", str(FIXTURE)])

    _restore()
    assert result.exit_code == 0, result.output
    assert "config.toml" in result.output
    assert "终止原因: final_answer" in result.output


def test_ask_exits_nonzero_when_not_final_answer() -> None:
    _inject(FakeProvider([fault_step(FaultKind.FATAL)]))

    result = runner.invoke(cli.app, ["ask", "问题", "-w", str(FIXTURE)])

    _restore()
    assert result.exit_code == 1
    assert "终止原因: failed" in result.output


def test_ask_without_api_key_reports_config_error() -> None:
    result = runner.invoke(cli.app, ["ask", "问题", "-w", str(FIXTURE)])

    assert result.exit_code == 2
    combined = result.output + result.stderr
    assert "RAR_PROVIDER_API_KEY" in combined


def test_show_events_prints_timeline() -> None:
    _inject(FakeProvider([text_step("好的")]))

    result = runner.invoke(cli.app, ["ask", "问题", "-w", str(FIXTURE), "--show-events"])

    _restore()
    assert result.exit_code == 0
    assert "run.started" in result.output
    assert "model.requested" in result.output


def test_run_fixture_passes_seed_case() -> None:
    result = runner.invoke(cli.app, ["run", "--fixture", str(SEED_CASE)])

    assert result.exit_code == 0, result.output
    assert "PASS m1_config_load_order" in result.output
    assert "no_file_changes" in result.output


def test_run_fixture_reports_failure(tmp_path: Path) -> None:
    case = tmp_path / "broken.yaml"
    case.write_text(
        """
id: should_fail
category: repository_qa
fixture: examples/small_repo
prompt: "配置顺序？"
limits: {max_steps: 4}
script:
  - text: "我不知道"
assertions:
  - type: answer_contains
    value: ["config.toml"]
""",
        encoding="utf-8",
    )

    result = runner.invoke(cli.app, ["run", "--fixture", str(case)])

    assert result.exit_code == 1
    assert "FAIL should_fail" in result.output
    assert "config.toml" in result.output


def test_run_fixture_rejects_invalid_yaml(tmp_path: Path) -> None:
    case = tmp_path / "bad.yaml"
    case.write_text("id: [unclosed\n", encoding="utf-8")

    result = runner.invoke(cli.app, ["run", "--fixture", str(case)])

    assert result.exit_code == 2
    assert "case 执行失败" in (result.output + result.stderr)


def test_ask_with_explicit_config_file(tmp_path: Path) -> None:
    config = tmp_path / "reliable-agent.toml"
    config.write_text("[runtime]\nmax_steps = 3\n", encoding="utf-8")
    _inject(FakeProvider([text_step("ok")]))

    result = runner.invoke(cli.app, ["ask", "问题", "-w", str(FIXTURE), "--config", str(config)])

    _restore()
    assert result.exit_code == 0


def test_ask_with_missing_config_file(tmp_path: Path) -> None:
    result = runner.invoke(
        cli.app, ["ask", "问题", "-w", str(FIXTURE), "--config", str(tmp_path / "nope.toml")]
    )

    assert result.exit_code == 2
    assert "配置错误" in (result.output + result.stderr)


def test_workspace_must_exist(tmp_path: Path) -> None:
    _inject(FakeProvider([text_step("ok")]))

    result = runner.invoke(cli.app, ["ask", "问题", "-w", str(tmp_path / "missing")])

    _restore()
    assert result.exit_code == 2
    assert "工作区不存在" in (result.output + result.stderr)
