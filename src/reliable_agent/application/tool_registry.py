"""工具注册表：唯一执行入口，策略门控 + 参数校验 + 结果归一（规范 §6.3）。

三条不变量：

1. 工具名唯一，重复注册立即失败（不是覆盖、不是警告）。
2. 未注册的工具不执行，返回结构化 `tool_not_found`，绝不抛出到循环层。
3. 任何调用都先经过 `Policy`；拒绝路径不触达工具实现。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from reliable_agent.domain.context import PolicyContext, ToolContext
from reliable_agent.domain.digest import stable_digest
from reliable_agent.domain.errors import DomainValidationError, ErrorCode, ToolError
from reliable_agent.domain.messages import ToolCall
from reliable_agent.domain.policy import PolicyDecision, PolicyResult
from reliable_agent.domain.protocols import Policy, Sandbox
from reliable_agent.domain.tools import Tool, ToolResult, ToolResultStatus

_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class InMemoryToolRegistry:
    """M1 注册表：进程内、按注册顺序暴露 schema。"""

    __slots__ = ("_policy", "_sandbox", "_tools")

    def __init__(self, policy: Policy, *, sandbox: Sandbox | None = None) -> None:
        self._policy = policy
        # 没有注入沙箱时，探测结果恒为 False：不伪装已隔离。
        self._sandbox = sandbox
        self._tools: dict[str, Tool] = {}

    @property
    def sandbox_available(self) -> bool:
        return self._sandbox is not None and self._sandbox.probe()

    # ---- 注册 -------------------------------------------------------------

    def register(self, tool: Tool) -> None:
        name = tool.name
        if not _NAME_PATTERN.fullmatch(name):
            raise DomainValidationError(f"非法工具名 {name!r}：必须匹配 {_NAME_PATTERN.pattern}")
        if name in self._tools:
            raise DomainValidationError(f"工具名重复注册：{name}")
        _assert_model_facing_schema(name, tool.input_schema)
        self._tools[name] = tool

    def schemas(self) -> Sequence[Mapping[str, Any]]:
        """返回规范 §7.1 形态的工具定义，供 Provider 适配层转换。"""
        return tuple(
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": dict(tool.input_schema),
                "risk": tool.risk.value,
                "side_effect": tool.side_effect.value,
            }
            for tool in self._tools.values()
        )

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> tuple[str, ...]:
        return tuple(self._tools)

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    # ---- 执行 -------------------------------------------------------------

    async def preflight(self, call: ToolCall, ctx: ToolContext) -> PolicyResult | None:
        """只做策略判定，不执行工具；未知工具返回 None。

        AgentLoop 在持久化模式下用它在 claim 之前确认"是否会真正执行"。
        实际执行仍走 `invoke`（并再次经过策略判定），这里不构成第二个执行入口。
        """
        self._check_tool_context(call, ctx)
        tool = self._tools.get(call.name)
        if tool is None:
            return None
        return await self._policy.evaluate(call, self._policy_context(tool, call, ctx))

    async def invoke(self, call: ToolCall, ctx: ToolContext) -> ToolResult:
        self._check_tool_context(call, ctx)

        tool = self._tools.get(call.name)
        if tool is None:
            return ToolResult.failure(
                call.id,
                ToolError.of(
                    ErrorCode.TOOL_NOT_FOUND,
                    "未注册的工具："
                    f"{call.name}。可用工具：{', '.join(sorted(self._tools)) or '无'}",
                ),
                metadata={"available_tools": sorted(self._tools)},
            )

        decision = await self._policy.evaluate(call, self._policy_context(tool, call, ctx))

        if decision.decision is PolicyDecision.DENY:
            return ToolResult(
                call_id=call.id,
                status=ToolResultStatus.DENIED,
                error=ToolError.of(
                    ErrorCode.PERMISSION_DENIED,
                    decision.user_message,
                    details={"reason_code": decision.reason_code.value},
                ),
                metadata={"policy": decision.reason_code.value},
            )

        if decision.decision is PolicyDecision.REQUIRE_APPROVAL:
            # M1 没有审批通道：仍然不执行，但错误码要能让模型/用户看懂"是被策略拦下的"。
            return ToolResult(
                call_id=call.id,
                status=ToolResultStatus.DENIED,
                error=ToolError.of(
                    ErrorCode.APPROVAL_REQUIRED,
                    decision.user_message,
                    details={"reason_code": decision.reason_code.value},
                ),
                metadata={"policy": decision.reason_code.value},
            )

        return await tool.execute(call.arguments, ctx)

    @staticmethod
    def _check_tool_context(call: ToolCall, ctx: ToolContext) -> None:
        if ctx.tool_call_id != call.id:
            raise DomainValidationError(
                "ToolContext.tool_call_id 必须与 ToolCall.id 一致，"
                f"收到 {ctx.tool_call_id!r} 与 {call.id!r}"
            )

    def _policy_context(self, tool: Tool, call: ToolCall, ctx: ToolContext) -> PolicyContext:
        return PolicyContext(
            run_id=ctx.run_id,
            step=ctx.step,
            workspace_root=ctx.workspace_root,
            declared_risk=tool.risk,
            declared_side_effect=tool.side_effect,
            normalized_args=call.arguments,
            args_digest=stable_digest(dict(call.arguments)),
            sandbox_available=self.sandbox_available,
            grants=tuple(ctx.approvals),
            prior_calls=(),
        )


def _assert_model_facing_schema(name: str, schema: Mapping[str, Any]) -> None:
    """守住 ADR-0003 §2 的约定：M1 的 schema 必须扁平且禁止额外字段。"""
    if schema.get("type") != "object":
        raise DomainValidationError(f"工具 {name} 的 input_schema 顶层必须是 object")
    if schema.get("additionalProperties") is not False:
        raise DomainValidationError(f"工具 {name} 的 input_schema 必须禁止额外字段")
    if "$defs" in schema or "$ref" in json.dumps(schema, ensure_ascii=False):
        raise DomainValidationError(f"工具 {name} 的 input_schema 含嵌套定义（$defs/$ref）")
