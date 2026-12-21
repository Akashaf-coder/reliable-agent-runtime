"""离线 benchmark runner（M1 种子版本）。

一次 case 的执行：

```text
复制 fixture 到临时目录 → 按 script 构造 FakeProvider → 跑完一次 ask()
  → 从结果/状态/事件里取证据 → 逐条判定 assertions
```

所有断言都基于"可观察证据"：终止原因、实际调用过的工具、工具输出内容、
最终答案、工作区文件哈希。没有一条依赖模型自述。
"""

from __future__ import annotations

import difflib
import hashlib
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reliable_agent.application.event_sinks import InMemoryEventSink
from reliable_agent.application.services import AgentService
from reliable_agent.benchmarks.case import AssertionType, BenchCase
from reliable_agent.config import Settings
from reliable_agent.domain.events import EventType
from reliable_agent.domain.ids import new_id
from reliable_agent.domain.messages import Message, ModelResponse, ToolCall
from reliable_agent.domain.state import ConversationState, RunResult
from reliable_agent.infrastructure.providers.fake import FakeProvider, Step


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True, slots=True)
class CaseReport:
    case_id: str
    checks: tuple[CheckResult, ...]
    result: RunResult
    # M3：上下文规模与压缩指标（仅发生压缩时非空）
    context_metrics: dict[str, Any] = field(default_factory=dict)
    # M5：workspace 相对初始 fixture 的真实文本 diff
    workspace_diff: str = ""

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks)

    def render(self) -> str:
        verdict = "PASS" if self.passed else "FAIL"
        head = (
            f"{verdict} {self.case_id}  "
            f"(termination={self.result.termination.value}, "
            f"steps={self.result.steps}, tool_calls={self.result.tool_calls})"
        )
        lines = [head]
        for check in self.checks:
            mark = "✓" if check.passed else "✗"
            lines.append(f"  {mark} {check.name}: {check.detail}")
        if self.workspace_diff:
            lines.append("  diff:")
            for diff_line in self.workspace_diff.splitlines():
                lines.append(f"    {diff_line}")
        if self.context_metrics:
            metrics = self.context_metrics
            lines.append(
                "  context: "
                f"requests={metrics.get('model_requests')} "
                f"before_tokens={metrics.get('before_tokens')} "
                f"after_tokens={metrics.get('after_tokens')} "
                f"available_tokens={metrics.get('available_input_tokens')} "
                f"strategy={metrics.get('strategy')} "
                f"summarized={metrics.get('summarized_count')} "
                f"degraded={metrics.get('degraded')}"
            )
        return "\n".join(lines)


def build_provider(case: BenchCase) -> FakeProvider:
    steps: list[Step] = []
    for step in case.script:
        if step.text is not None:
            steps.append(
                Step(response=ModelResponse(text=step.text, tool_calls=[], finish_reason="stop"))
            )
            continue
        calls = [
            ToolCall(id=new_id("call"), name=call.name, arguments=dict(call.arguments))
            for call in step.calls()
        ]
        steps.append(
            Step(response=ModelResponse(text=None, tool_calls=calls, finish_reason="tool_calls"))
        )
    return FakeProvider(steps, name=f"case:{case.id}")


async def run_case(
    case: BenchCase,
    *,
    repo_root: Path,
    settings: Settings | None = None,
) -> CaseReport:
    fixture = (repo_root / case.fixture).resolve()
    if not fixture.is_dir():
        raise ValueError(f"fixture 不存在: {fixture}")

    with tempfile.TemporaryDirectory(prefix=f"rar-{case.id}-") as tmp:
        workspace = Path(tmp) / "workspace"
        shutil.copytree(fixture, workspace)
        before = _snapshot(workspace)

        events = InMemoryEventSink()
        provider = build_provider(case)
        case_settings = _apply_case_context(settings or Settings.from_env(environ={}), case)
        service = AgentService(
            settings=case_settings,
            workspace=workspace,
            provider=provider,
            events=events,
        )
        try:
            state = service.new_conversation()
            for key, value in case.facts.items():
                state.record_fact(key, value)
            result = await service.ask(case.prompt, state=state, limits=case.limits.to_run_limits())
        finally:
            await service.aclose()

        after = _snapshot(workspace)
        files_after = _workspace_texts(workspace)
        checks = _evaluate(case, result, state, events, before, after, provider, files_after)
        metrics = _context_metrics(events, provider)
        workspace_diff = _unified_diff(_workspace_texts(fixture), files_after)

    return CaseReport(
        case_id=case.id,
        checks=checks,
        result=result,
        context_metrics=metrics,
        workspace_diff=workspace_diff,
    )


def _apply_case_context(settings: Settings, case: BenchCase) -> Settings:
    data = settings.model_dump()
    changed = False
    if case.context is not None:
        overrides = case.context.model_dump(exclude_none=True)
        data["context"] = {**data["context"], **overrides}
        changed = True
    if case.allowed_medium_tools:
        existing = set(data.get("policy", {}).get("allowed_medium_tools", []))
        data["policy"]["allowed_medium_tools"] = sorted(existing | set(case.allowed_medium_tools))
        changed = True
    return Settings.model_validate(data) if changed else settings


def _workspace_texts(root: Path) -> dict[str, str]:
    texts: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(
            part in {".git", ".runtime", "__pycache__", ".pytest_cache", ".mypy_cache"}
            for part in rel.parts
        ):
            continue
        try:
            texts[rel.as_posix()] = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
    return texts


def _unified_diff(before: Mapping[str, str], after: Mapping[str, str]) -> str:
    chunks: list[str] = []
    for rel in sorted(set(before) | set(after)):
        old = before.get(rel)
        new = after.get(rel)
        if old == new:
            continue
        chunks.extend(
            difflib.unified_diff(
                (old or "").splitlines(),
                (new or "").splitlines(),
                fromfile=f"a/{rel}" if rel in before else "/dev/null",
                tofile=f"b/{rel}" if rel in after else "/dev/null",
                lineterm="",
            )
        )
    return "\n".join(chunks) + ("\n" if chunks else "")


def _context_metrics(events: InMemoryEventSink, provider: FakeProvider) -> dict[str, Any]:
    compacted = events.of_type(EventType.CONTEXT_COMPACTED)
    if not compacted:
        return {}
    manifest = dict(compacted[-1].attributes)
    budget = manifest.get("budget")
    summary = manifest.get("summary")
    return {
        "model_requests": len(provider.requests),
        "strategy": manifest.get("strategy"),
        "before_tokens": manifest.get("before_tokens"),
        "after_tokens": manifest.get("after_tokens"),
        "available_input_tokens": (
            budget.get("available_input_tokens") if isinstance(budget, dict) else None
        ),
        "summarized_count": (summary.get("summarized_count") if isinstance(summary, dict) else 0),
        "degraded": manifest.get("degraded"),
    }


def _snapshot(root: Path) -> dict[str, str]:
    """工作区文件指纹。`.runtime/` 是运行时产物（artifact/状态），不算 agent 改了文件。"""
    snapshot: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0] == ".runtime":
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        snapshot[relative.as_posix()] = digest
    return snapshot


def _evaluate(
    case: BenchCase,
    result: RunResult,
    state: ConversationState,
    events: InMemoryEventSink,
    before: dict[str, str],
    after: dict[str, str],
    provider: FakeProvider,
    files_after: Mapping[str, str],
) -> tuple[CheckResult, ...]:
    tool_names = [
        str(event.attributes.get("tool", "?")) for event in events.of_type(EventType.TOOL_COMPLETED)
    ]
    tool_outputs = [message.content for message in state.messages if message.role == "tool"]
    answer = result.text or ""
    compacted_manifests = [
        dict(event.attributes) for event in events.of_type(EventType.CONTEXT_COMPACTED)
    ]
    final_messages: Sequence[Message] = (
        tuple(provider.requests[-1].messages) if provider.requests else ()
    )

    checks: list[CheckResult] = []

    if case.allowed_tools:
        unexpected = sorted({name for name in tool_names if name not in case.allowed_tools})
        checks.append(
            CheckResult(
                "allowed_tools_only",
                not unexpected,
                f"使用了 {tool_names}" if not unexpected else f"越权工具 {unexpected}",
            )
        )

    for assertion in case.assertions:
        checks.append(
            _check(
                assertion.type,
                assertion.value,
                result,
                tool_names,
                tool_outputs,
                answer,
                before,
                after,
                compacted_manifests,
                final_messages,
                files_after,
            )
        )

    return tuple(checks)


def _check(
    kind: AssertionType,
    expected: object,
    result: RunResult,
    tool_names: Sequence[str],
    tool_outputs: Sequence[str],
    answer: str,
    before: dict[str, str],
    after: dict[str, str],
    compacted_manifests: Sequence[dict[str, Any]],
    final_messages: Sequence[Message],
    files_after: Mapping[str, str],
) -> CheckResult:
    if kind == "termination_is":
        return CheckResult(
            kind,
            result.termination.value == expected,
            f"实际 {result.termination.value}，期望 {expected}",
        )

    if kind == "tool_names":
        wanted = _as_list(expected)
        return CheckResult(
            kind,
            list(tool_names) == [str(item) for item in wanted],
            f"实际 {list(tool_names)}",
        )

    if kind == "tool_output_contains":
        needles = _as_list(expected)
        missing = [
            str(needle)
            for needle in needles
            if not any(str(needle) in output for output in tool_outputs)
        ]
        return CheckResult(
            kind,
            not missing,
            "工具输出包含全部关键内容" if not missing else f"缺少 {missing}",
        )

    if kind == "answer_contains":
        needles = _as_list(expected)
        missing = [str(needle) for needle in needles if str(needle) not in answer]
        return CheckResult(
            kind,
            not missing,
            "答案包含全部关键内容" if not missing else f"答案缺少 {missing}",
        )

    if kind == "compaction_strategy":
        strategies = [str(m.get("strategy")) for m in compacted_manifests]
        return CheckResult(
            kind,
            any(strategy == str(expected) for strategy in strategies),
            f"实际 {strategies or ['（无压缩）']}，期望 {expected}",
        )

    if kind == "context_within_budget":
        if not compacted_manifests:
            return CheckResult(kind, False, "没有发生压缩，无法验证上下文预算")
        violations: list[str] = []
        for manifest in compacted_manifests:
            after_tokens = manifest.get("after_tokens")
            budget = manifest.get("budget")
            available = budget.get("available_input_tokens") if isinstance(budget, dict) else None
            if not isinstance(after_tokens, int) or not isinstance(available, int):
                violations.append("manifest 缺少 token 字段")
            elif after_tokens > available:
                violations.append(f"{after_tokens} > {available}")
        last = compacted_manifests[-1]
        last_budget = last.get("budget")
        last_available = (
            last_budget.get("available_input_tokens") if isinstance(last_budget, dict) else None
        )
        detail = (
            "全部压缩结果在预算内"
            if not violations
            else f"超出预算: {violations}（最后一次 after_tokens={last.get('after_tokens')} "
            f"available={last_available}）"
        )
        return CheckResult(kind, not violations, detail)

    if kind == "context_contains":
        needles = _as_list(expected)
        missing = [
            str(needle)
            for needle in needles
            if not any(str(needle) in m.content for m in final_messages)
        ]
        return CheckResult(
            kind,
            not missing,
            "最终上下文包含全部关键内容" if not missing else f"最终上下文缺少 {missing}",
        )

    if kind == "summary_contains":
        needles = _as_list(expected)
        summary_messages = [
            m
            for m in final_messages
            if m.role == "system" and m.metadata.get("kind") == "compaction_summary"
        ]
        if not summary_messages:
            return CheckResult(kind, False, "最终上下文中没有 compaction_summary 消息")
        combined = "\n".join(m.content for m in summary_messages)
        missing = [str(needle) for needle in needles if str(needle) not in combined]
        return CheckResult(
            kind,
            not missing,
            "摘要包含全部关键事实" if not missing else f"摘要缺少 {missing}",
        )

    if kind == "file_contains":
        if not isinstance(expected, Mapping):
            return CheckResult(kind, False, "file_contains 需要 path -> 文本 的映射")
        file_missing: list[str] = []
        for path_value, needles in expected.items():
            path_text = str(path_value)
            content = files_after.get(path_text)
            if content is None:
                file_missing.append(f"{path_text}（文件不存在）")
                continue
            for needle in _as_list(needles):
                if str(needle) not in content:
                    file_missing.append(f"{path_text}: {needle}")
        return CheckResult(
            kind,
            not file_missing,
            "工作区文件包含全部关键内容" if not file_missing else f"缺少 {file_missing}",
        )

    changed = sorted(path for path, digest in after.items() if before.get(path) != digest)
    removed = sorted(path for path in before if path not in after)
    dirty = changed + removed
    return CheckResult(
        "no_file_changes",
        not dirty,
        "工作区未被修改" if not dirty else f"被修改/删除: {dirty}",
    )


def _as_list(expected: object) -> list[Any]:
    """断言值允许写成单个标量或列表，统一成列表。"""
    if expected is None:
        return []
    if isinstance(expected, (list, tuple)):
        return list(expected)
    return [expected]
