"""配置加载：默认值 → TOML → 环境变量，以及"密钥只从环境变量来"。"""

from __future__ import annotations

from pathlib import Path

import pytest

from reliable_agent.config import ConfigError, Settings

ENV_BASE = {"RAR_PROVIDER_API_KEY": "sk-test"}


def test_defaults_without_any_input() -> None:
    settings = Settings.from_env(environ={})

    assert settings.provider.base_url == "https://api.openai.com/v1"
    assert settings.provider.has_credentials is False
    assert settings.runtime.max_steps == 12
    assert settings.tools.max_output_bytes == 200_000


def test_env_overrides_defaults() -> None:
    settings = Settings.from_env(
        environ={
            **ENV_BASE,
            "RAR_PROVIDER_BASE_URL": "https://api.deepseek.com/v1",
            "RAR_PROVIDER_MODEL": "deepseek-chat",
            "RAR_MAX_STEPS": "4",
            "RAR_DEADLINE_SECONDS": "30.5",
            "RAR_MAX_OUTPUT_BYTES": "4096",
        }
    )

    assert settings.provider.base_url == "https://api.deepseek.com/v1"
    assert settings.provider.model == "deepseek-chat"
    assert settings.runtime.max_steps == 4
    assert settings.runtime.deadline_seconds == 30.5
    assert settings.tools.max_output_bytes == 4096


def test_api_key_comes_from_env_only() -> None:
    settings = Settings.from_env(environ=ENV_BASE)

    assert settings.provider.has_credentials is True
    assert settings.provider.api_key is not None
    # SecretStr 不得把明文带进 repr / 日志
    assert "sk-test" not in repr(settings.provider.api_key)


def test_toml_file_is_loaded(tmp_path: Path) -> None:
    config = tmp_path / "reliable-agent.toml"
    config.write_text(
        """
[runtime]
max_steps = 3

[provider]
model = "from-file"

[tools]
max_output_bytes = 2048
""",
        encoding="utf-8",
    )

    settings = Settings.load(config, environ=ENV_BASE)

    assert settings.runtime.max_steps == 3
    assert settings.provider.model == "from-file"
    assert settings.tools.max_output_bytes == 2048


def test_env_beats_file(tmp_path: Path) -> None:
    config = tmp_path / "reliable-agent.toml"
    config.write_text("[runtime]\nmax_steps = 3\n", encoding="utf-8")

    settings = Settings.load(config, environ={**ENV_BASE, "RAR_MAX_STEPS": "9"})

    assert settings.runtime.max_steps == 9


def test_default_file_name_is_discovered(tmp_path: Path) -> None:
    (tmp_path / "reliable-agent.toml").write_text("[runtime]\nmax_steps = 2\n", encoding="utf-8")

    settings = Settings.load(environ=ENV_BASE, search_cwd=tmp_path)

    assert settings.runtime.max_steps == 2


def test_missing_config_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="不存在"):
        Settings.load(tmp_path / "nope.toml", environ={})


def test_api_key_in_file_is_rejected(tmp_path: Path) -> None:
    config = tmp_path / "reliable-agent.toml"
    config.write_text('[provider]\napi_key = "sk-leaked"\n', encoding="utf-8")

    with pytest.raises(ConfigError) as excinfo:
        Settings.load(config, environ={})

    assert excinfo.value.field == "provider.api_key"
    assert "环境变量" in str(excinfo.value)


def test_unknown_field_is_rejected_with_field_name(tmp_path: Path) -> None:
    config = tmp_path / "reliable-agent.toml"
    config.write_text("[runtime]\nmax_stepz = 3\n", encoding="utf-8")

    with pytest.raises(ConfigError) as excinfo:
        Settings.load(config, environ={})

    assert excinfo.value.field is not None
    assert "max_stepz" in str(excinfo.value)


def test_out_of_range_value_is_rejected(tmp_path: Path) -> None:
    config = tmp_path / "reliable-agent.toml"
    config.write_text("[provider]\nmax_attempts = 99\n", encoding="utf-8")

    with pytest.raises(ConfigError) as excinfo:
        Settings.load(config, environ={})

    assert excinfo.value.field == "provider.max_attempts"


def test_bad_env_number_is_rejected() -> None:
    with pytest.raises(ConfigError) as excinfo:
        Settings.from_env(environ={"RAR_MAX_STEPS": "many"})

    assert excinfo.value.field == "max_steps"


def test_limits_and_tool_config_mapping() -> None:
    settings = Settings.from_env(environ={**ENV_BASE, "RAR_MAX_STEPS": "5"})

    limits = settings.limits()
    runtime = settings.tools.to_runtime_config()

    assert limits.max_steps == 5
    assert runtime.max_output_bytes == settings.tools.max_output_bytes


def test_policy_allowlist_is_loaded(tmp_path: Path) -> None:
    config = tmp_path / "reliable-agent.toml"
    config.write_text('[policy]\nallowed_medium_tools = ["run_command"]\n', encoding="utf-8")

    settings = Settings.load(config, environ={})

    assert settings.policy.allowed_medium_tools == ["run_command"]


def test_command_allowlist_allows_per_call_approval(tmp_path: Path) -> None:
    """M2 起不再要求预批准：命令白名单可以配合逐次审批使用。"""
    config = tmp_path / "reliable-agent.toml"
    config.write_text('[tools]\ncommand_allowlist = ["ls"]\n', encoding="utf-8")

    settings = Settings.load(config, environ={})

    assert settings.tools.command_allowlist == ["ls"]


def test_approval_timeout_default_and_env_override() -> None:
    assert Settings.from_env(environ={}).policy.approval_timeout_seconds == 300.0

    settings = Settings.from_env(environ={"RAR_APPROVAL_TIMEOUT_SECONDS": "30"})

    assert settings.policy.approval_timeout_seconds == 30.0


def test_approval_timeout_must_be_positive() -> None:
    with pytest.raises(ConfigError) as excinfo:
        Settings.from_env(environ={"RAR_APPROVAL_TIMEOUT_SECONDS": "0"})

    assert excinfo.value.field == "policy.approval_timeout_seconds"


def test_command_allowlist_is_accepted_with_policy_permission(tmp_path: Path) -> None:
    config = tmp_path / "reliable-agent.toml"
    config.write_text(
        '[policy]\nallowed_medium_tools = ["run_command"]\n'
        '[tools]\ncommand_allowlist = ["ls", "wc"]\n',
        encoding="utf-8",
    )

    settings = Settings.load(config, environ={})

    assert settings.tools.command_allowlist == ["ls", "wc"]


def test_context_defaults() -> None:
    settings = Settings.from_env(environ={})

    assert settings.context.max_input_tokens == 128_000
    assert settings.context.reserved_output_tokens == 2048
    assert settings.context.safety_margin_tokens == 512
    assert settings.context.max_tool_output_tokens == 2000
    assert settings.context.keep_recent_messages == 6
    budget = settings.context.to_budget()
    assert budget.available_input_tokens == 128_000 - 2048 - 512


def test_context_env_overrides() -> None:
    settings = Settings.from_env(
        environ={
            "RAR_CONTEXT_MAX_INPUT_TOKENS": "8000",
            "RAR_CONTEXT_RESERVED_OUTPUT_TOKENS": "1000",
            "RAR_CONTEXT_SAFETY_MARGIN_TOKENS": "100",
            "RAR_CONTEXT_MAX_TOOL_OUTPUT_TOKENS": "500",
            "RAR_CONTEXT_KEEP_RECENT_MESSAGES": "4",
        }
    )

    assert settings.context.max_input_tokens == 8000
    assert settings.context.reserved_output_tokens == 1000
    assert settings.context.safety_margin_tokens == 100
    assert settings.context.max_tool_output_tokens == 500
    assert settings.context.keep_recent_messages == 4
    assert settings.context.to_budget().available_input_tokens == 6900


def test_context_rejects_non_positive_available_budget() -> None:
    with pytest.raises(ConfigError) as excinfo:
        Settings.from_env(
            environ={
                "RAR_CONTEXT_MAX_INPUT_TOKENS": "1000",
                "RAR_CONTEXT_RESERVED_OUTPUT_TOKENS": "900",
                "RAR_CONTEXT_SAFETY_MARGIN_TOKENS": "100",
            }
        )

    assert "context" in str(excinfo.value)


def test_project_instructions_max_bytes_default_and_env() -> None:
    assert Settings.from_env(environ={}).context.project_instructions_max_bytes == 64_000

    settings = Settings.from_env(environ={"RAR_CONTEXT_PROJECT_INSTRUCTIONS_MAX_BYTES": "1000"})

    assert settings.context.project_instructions_max_bytes == 1000
