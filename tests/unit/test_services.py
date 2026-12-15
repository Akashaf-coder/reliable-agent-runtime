"""装配层：命令工具只在显式允许时才出现在工具清单里。"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from reliable_agent.application.services import AgentService
from reliable_agent.config import ConfigError, Settings
from reliable_agent.domain.messages import ToolCall
from reliable_agent.infrastructure.providers.fake import FakeProvider, text_step, tool_step


def _settings(*, allowed: Sequence[str] = (), command_allowlist: Sequence[str] = ()) -> Settings:
    data = Settings.from_env(environ={}).model_dump()
    data["policy"]["allowed_medium_tools"] = list(allowed)
    data["tools"]["command_allowlist"] = list(command_allowlist)
    return Settings.model_validate(data)


def _service(tmp_path: Path, settings: Settings) -> AgentService:
    return AgentService(
        settings=settings, workspace=tmp_path, provider=FakeProvider([]), events=None
    )


def test_run_command_is_hidden_by_default(tmp_path: Path) -> None:
    service = _service(tmp_path, _settings())

    assert "run_command" not in service.tools
    assert set(service.tools.names()) == {"read_file", "search_text"}


def test_run_command_appears_when_approver_is_available(tmp_path: Path) -> None:
    from reliable_agent.application.approvers import ScriptedApprover

    service = AgentService(
        settings=_settings(),
        workspace=tmp_path,
        provider=FakeProvider([]),
        approver=ScriptedApprover(),
    )

    assert "run_command" in service.tools


def test_run_command_appears_when_allowed(tmp_path: Path) -> None:
    service = _service(tmp_path, _settings(allowed=["run_command"], command_allowlist=["ls"]))

    assert "run_command" in service.tools
    schema = next(item for item in service.tools.schemas() if item["name"] == "run_command")
    assert schema["risk"] == "medium"
    assert schema["side_effect"] == "local_write"


def test_missing_credentials_raise_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="RAR_PROVIDER_API_KEY"):
        AgentService(settings=Settings.from_env(environ={}), workspace=tmp_path)


def test_workspace_must_be_directory(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="工作区不存在"):
        AgentService(
            settings=_settings(),
            workspace=tmp_path / "missing",
            provider=FakeProvider([]),
        )


async def test_read_roots_can_be_narrowed(tmp_path: Path) -> None:
    """配置把读根收窄到 app/ 后，读工作区根下的 secret.txt 应该被拒。"""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "ok.txt").write_text("fine\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("nope\n", encoding="utf-8")

    data = _settings().model_dump()
    data["tools"]["read_roots"] = ["app"]
    settings = Settings.model_validate(data)
    provider = FakeProvider(
        [
            tool_step(ToolCall(id="call_1", name="read_file", arguments={"path": "secret.txt"})),
            text_step("被拒了，我读 app/ok.txt"),
        ]
    )
    service = AgentService(settings=settings, workspace=tmp_path, provider=provider)
    state = service.new_conversation()

    result = await service.ask("读 secret.txt", state=state)

    assert result.termination.value == "final_answer"
    tool_message = next(message for message in state.messages if message.role == "tool")
    assert "path_out_of_scope" in tool_message.content
