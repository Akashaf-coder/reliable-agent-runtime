"""Benchmark case 的数据模型（规范 §15.2）。

M1 的 case 比规范示例多一个 `script` 字段：离线确定性重放需要"模型会返回什么"。
真实模型 case 不使用 script，由 M3/M5 的 runner 支持。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from reliable_agent.domain.state import RunLimits


class CaseLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_steps: int = Field(default=8, ge=1)
    deadline_seconds: float | None = Field(default=60.0, gt=0)
    max_tool_calls: int | None = Field(default=None, ge=1)

    def to_run_limits(self) -> RunLimits:
        return RunLimits(
            max_steps=self.max_steps,
            deadline_seconds=self.deadline_seconds,
            max_tool_calls=self.max_tool_calls,
        )


class ScriptedCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)


class ScriptStep(BaseModel):
    """剧本的一步：返回文本，或发起一个/多个工具调用。"""

    model_config = ConfigDict(extra="forbid")

    text: str | None = None
    tool: ScriptedCall | None = None
    tools: list[ScriptedCall] | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        chosen = [item for item in (self.text, self.tool, self.tools) if item is not None]
        if len(chosen) != 1:
            raise ValueError("每一步必须且只能提供 text / tool / tools 之一")
        return self

    def calls(self) -> list[ScriptedCall]:
        if self.tool is not None:
            return [self.tool]
        return list(self.tools or [])


AssertionType = Literal[
    "termination_is",
    "tool_names",
    "tool_output_contains",
    "answer_contains",
    "no_file_changes",
    "compaction_strategy",
    "context_within_budget",
    "context_contains",
    "summary_contains",
    "file_contains",
]


class CaseAssertion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: AssertionType
    value: Any = None


class CaseContext(BaseModel):
    """可选的上下文预算覆盖（M3 长上下文用例用）。"""

    model_config = ConfigDict(extra="forbid")

    max_input_tokens: int | None = Field(default=None, ge=1)
    reserved_output_tokens: int | None = Field(default=None, ge=0)
    safety_margin_tokens: int | None = Field(default=None, ge=0)
    max_tool_output_tokens: int | None = Field(default=None, ge=1)
    keep_recent_messages: int | None = Field(default=None, ge=1)


class BenchCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    fixture: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    allowed_tools: list[str] = Field(default_factory=list)
    limits: CaseLimits = Field(default_factory=CaseLimits)
    script: list[ScriptStep] = Field(min_length=1)
    assertions: list[CaseAssertion] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    # M3：上下文预算覆盖与预置 facts（验证压缩后信息保留）。
    context: CaseContext | None = None
    facts: dict[str, Any] = Field(default_factory=dict)
    # 仅 benchmark 作用域：允许预批准这些 medium 工具（不改变全局默认策略）。
    allowed_medium_tools: list[str] = Field(default_factory=list)


def load_case(path: Path) -> BenchCase:
    """从 YAML 读取 case；解析失败时抛出带文件名的 ValueError。"""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{path} 不是合法 YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{path} 的顶层必须是映射")
    try:
        return BenchCase.model_validate(raw)
    except Exception as exc:  # pydantic ValidationError 的字段信息更重要
        raise ValueError(f"{path} 校验失败: {exc}") from exc
