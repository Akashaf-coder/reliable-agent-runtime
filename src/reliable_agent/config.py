"""运行时配置：TOML 文件 + 环境变量覆盖，全部经 Pydantic 校验。

两条安全规则：

1. **密钥只从环境变量读**。配置文件里出现 `api_key` 会被明确拒绝，而不是被静默忽略——
   否则用户会以为配置生效了，而密钥其实躺在版本库里。
2. **未知字段直接报错**（`extra="forbid"`）。拼错的键不会悄悄变成默认值。
"""

from __future__ import annotations

import os
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator

from reliable_agent.domain.context import ToolRuntimeConfig
from reliable_agent.domain.context_engine import ContextBudget
from reliable_agent.domain.state import RunLimits

DEFAULT_CONFIG_FILE: Final[str] = "reliable-agent.toml"

_ENV_KEYS: Final[Mapping[str, tuple[str, str]]] = {
    "RAR_PROVIDER_BASE_URL": ("provider", "base_url"),
    "RAR_PROVIDER_MODEL": ("provider", "model"),
    "RAR_PROVIDER_TIMEOUT_SECONDS": ("provider", "timeout_seconds"),
    "RAR_MAX_STEPS": ("runtime", "max_steps"),
    "RAR_DEADLINE_SECONDS": ("runtime", "deadline_seconds"),
    "RAR_MAX_TOOL_CALLS": ("runtime", "max_tool_calls"),
    "RAR_MAX_OUTPUT_BYTES": ("tools", "max_output_bytes"),
    "RAR_APPROVAL_TIMEOUT_SECONDS": ("policy", "approval_timeout_seconds"),
    "RAR_TOOL_MAX_RETRIES": ("tools", "max_retries"),
    "RAR_TOOL_RETRY_BACKOFF_SECONDS": ("tools", "retry_backoff_seconds"),
    "RAR_SANDBOX_REQUIRED": ("sandbox", "required"),
    "RAR_CONTEXT_MAX_INPUT_TOKENS": ("context", "max_input_tokens"),
    "RAR_CONTEXT_RESERVED_OUTPUT_TOKENS": ("context", "reserved_output_tokens"),
    "RAR_CONTEXT_SAFETY_MARGIN_TOKENS": ("context", "safety_margin_tokens"),
    "RAR_CONTEXT_MAX_TOOL_OUTPUT_TOKENS": ("context", "max_tool_output_tokens"),
    "RAR_CONTEXT_KEEP_RECENT_MESSAGES": ("context", "keep_recent_messages"),
    "RAR_CONTEXT_PROJECT_INSTRUCTIONS_MAX_BYTES": ("context", "project_instructions_max_bytes"),
    "RAR_PERSISTENCE_PATH": ("persistence", "path"),
    "RAR_PERSISTENCE_ENABLED": ("persistence", "enabled"),
    "RAR_CODING_MODE": ("coding", "mode"),
    "RAR_SKILLS_ENABLED": ("skills", "enabled"),
}
_API_KEY_ENV: Final[str] = "RAR_PROVIDER_API_KEY"


class ConfigError(Exception):
    """配置加载失败，带字段级说明。"""

    def __init__(self, message: str, *, field: str | None = None) -> None:
        self.field = field
        super().__init__(message if field is None else f"{field}: {message}")


class ProviderSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    timeout_seconds: float = Field(default=60.0, gt=0)
    max_attempts: int = Field(default=3, ge=1, le=10)
    # 只由环境变量填充，永远不会从文件读取。
    api_key: SecretStr | None = None

    @property
    def has_credentials(self) -> bool:
        return self.api_key is not None and bool(self.api_key.get_secret_value())


class RuntimeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_steps: int = Field(default=12, ge=1, le=200)
    deadline_seconds: float | None = Field(default=300.0, gt=0)
    max_tool_calls: int | None = Field(default=None, ge=1)


class PolicySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # 规范 §8.1：Medium 风险可按项目配置允许。默认空集 = 一律 fail-closed。
    allowed_medium_tools: list[str] = Field(default_factory=list)
    # 单次审批等待上限（ADR-0006 §5）；超时按拒绝处理。
    approval_timeout_seconds: float = Field(default=300.0, gt=0)


class SandboxSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # True 时要求有可用的隔离层；不可用时装配阶段显式失败（规范 §8.3）。
    required: bool = False


class ContextSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_input_tokens: int = Field(default=128_000, ge=1)
    reserved_output_tokens: int = Field(default=2048, ge=0)
    safety_margin_tokens: int = Field(default=512, ge=0)
    max_tool_output_tokens: int = Field(default=2000, ge=1)
    keep_recent_messages: int = Field(default=6, ge=1)
    project_instructions_max_bytes: int = Field(default=64_000, ge=1)

    @model_validator(mode="after")
    def _budget_is_positive(self) -> Self:
        available = self.max_input_tokens - self.reserved_output_tokens - self.safety_margin_tokens
        if available <= 0:
            raise ValueError(
                "context.max_input_tokens 必须大于 reserved_output_tokens + safety_margin_tokens"
            )
        return self

    def to_budget(self) -> ContextBudget:
        return ContextBudget(
            max_input_tokens=self.max_input_tokens,
            reserved_output_tokens=self.reserved_output_tokens,
            safety_margin_tokens=self.safety_margin_tokens,
        )


class PersistenceSettings(BaseModel):
    """SQLite 持久化路径（M4，ADR-0008 §1）。相对路径相对于 workspace。"""

    model_config = ConfigDict(extra="forbid")

    # 默认关闭以保持 M1–M3 的纯内存路径；启用后写入 path（相对 workspace）。
    enabled: bool = False
    path: str = Field(default=".runtime/state.db", min_length=1)


class CodingSettings(BaseModel):
    """Coding Agent 闭环配置（M5，ADR-0009）。"""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["execute", "plan"] = "execute"
    test_command: list[str] = Field(
        default_factory=lambda: [sys.executable, "-m", "pytest", "-q"],
        min_length=1,
        description="run_tests 使用的测试命令参数数组（无 shell）",
    )

    @model_validator(mode="after")
    def _command_not_empty(self) -> Self:
        if any(not item for item in self.test_command):
            raise ValueError("coding.test_command 不能包含空字符串")
        return self


class SkillsSettings(BaseModel):
    """Skills 加载与信任边界（M6，ADR-0010）。"""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    dir: str = Field(default=".skills", min_length=1)
    trusted: list[str] = Field(default_factory=list)
    max_bytes: int = Field(default=64_000, ge=1)


class ToolSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    read_roots: list[str] = Field(default_factory=lambda: ["."])
    write_roots: list[str] = Field(default_factory=lambda: ["."])
    default_timeout_seconds: float = Field(default=30.0, gt=0)
    max_output_bytes: int = Field(default=200_000, ge=1024)
    # 仅对无副作用工具生效；有副作用的调用绝不自动重试。
    max_retries: int = Field(default=1, ge=0, le=5)
    retry_backoff_seconds: float = Field(default=0.1, ge=0, le=30)
    # 空列表表示使用工具内置的窄白名单。
    command_allowlist: list[str] = Field(default_factory=list)

    def to_runtime_config(self) -> ToolRuntimeConfig:
        return ToolRuntimeConfig(
            default_timeout_seconds=self.default_timeout_seconds,
            max_output_bytes=self.max_output_bytes,
            max_retries=self.max_retries,
            retry_backoff_seconds=self.retry_backoff_seconds,
        )


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: ProviderSettings = Field(default_factory=ProviderSettings)
    runtime: RuntimeSettings = Field(default_factory=RuntimeSettings)
    tools: ToolSettings = Field(default_factory=ToolSettings)
    policy: PolicySettings = Field(default_factory=PolicySettings)
    sandbox: SandboxSettings = Field(default_factory=SandboxSettings)
    context: ContextSettings = Field(default_factory=ContextSettings)
    persistence: PersistenceSettings = Field(default_factory=PersistenceSettings)
    coding: CodingSettings = Field(default_factory=CodingSettings)
    skills: SkillsSettings = Field(default_factory=SkillsSettings)

    # ---- 加载 -------------------------------------------------------------

    @classmethod
    def load(
        cls,
        path: Path | None = None,
        *,
        environ: Mapping[str, str] | None = None,
        search_cwd: Path | None = None,
    ) -> Settings:
        """按"文件 → 环境变量"的覆盖顺序加载；`path` 为 None 时在 cwd 找默认文件名。"""
        env = dict(os.environ if environ is None else environ)
        data = _read_file(path, search_cwd) if (path is not None or search_cwd is not None) else {}
        return cls._build(data, env)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """只读环境变量，不碰文件系统（CI 与测试用）。"""
        env = dict(os.environ if environ is None else environ)
        return cls._build({}, env)

    @classmethod
    def _build(cls, data: dict[str, Any], env: Mapping[str, str]) -> Settings:
        _merge_env(data, env)
        try:
            settings = cls.model_validate(data)
        except ValidationError as exc:
            field, message = _first_error(exc)
            raise ConfigError(message, field=field) from exc

        api_key = env.get(_API_KEY_ENV, "").strip()
        if api_key:
            settings.provider.api_key = SecretStr(api_key)
        return settings

    def limits(self) -> RunLimits:
        return RunLimits(
            max_steps=self.runtime.max_steps,
            deadline_seconds=self.runtime.deadline_seconds,
            max_tool_calls=self.runtime.max_tool_calls,
        )


def _read_file(path: Path | None, search_cwd: Path | None) -> dict[str, Any]:
    target = path
    if target is None and search_cwd is not None:
        candidate = search_cwd / DEFAULT_CONFIG_FILE
        target = candidate if candidate.is_file() else None
    if target is None:
        return {}
    if not target.is_file():
        raise ConfigError(f"配置文件不存在: {target}")
    try:
        with target.open("rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"TOML 解析失败: {exc}") from exc

    _reject_inline_secret(data, target)
    return data


def _reject_inline_secret(data: Mapping[str, Any], path: Path) -> None:
    provider = data.get("provider")
    if isinstance(provider, Mapping) and "api_key" in provider:
        raise ConfigError(
            f"{path} 中出现 api_key：密钥只能通过环境变量 {_API_KEY_ENV} 提供",
            field="provider.api_key",
        )


def _merge_env(data: dict[str, Any], env: Mapping[str, str]) -> None:
    for env_key, (section, field) in _ENV_KEYS.items():
        raw = env.get(env_key, "").strip()
        if not raw:
            continue
        target = data.setdefault(section, {})
        if not isinstance(target, dict):
            raise ConfigError(f"配置节 {section} 必须是表（table）", field=section)
        target[field] = _coerce(raw, field)


def _coerce(raw: str, field: str) -> Any:
    if field in {
        "max_steps",
        "max_tool_calls",
        "max_output_bytes",
        "max_attempts",
        "max_retries",
        "max_input_tokens",
        "reserved_output_tokens",
        "safety_margin_tokens",
        "max_tool_output_tokens",
        "keep_recent_messages",
        "project_instructions_max_bytes",
    }:
        try:
            return int(raw)
        except ValueError as exc:
            raise ConfigError(f"需要整数，收到 {raw!r}", field=field) from exc
    if field in {
        "deadline_seconds",
        "timeout_seconds",
        "approval_timeout_seconds",
        "retry_backoff_seconds",
    }:
        try:
            return float(raw)
        except ValueError as exc:
            raise ConfigError(f"需要数字，收到 {raw!r}", field=field) from exc
    if field in {"required", "enabled"}:
        lowered = raw.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
        raise ConfigError(f"需要布尔值，收到 {raw!r}", field=field)
    return raw


def _first_error(exc: ValidationError) -> tuple[str, str]:
    error = exc.errors()[0]
    field = ".".join(str(part) for part in error["loc"]) or "<root>"
    return field, str(error["msg"])
