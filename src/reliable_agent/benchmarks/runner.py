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

import hashlib
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from reliable_agent.application.event_sinks import InMemoryEventSink
from reliable_agent.application.services import AgentService
from reliable_agent.benchmarks.case import AssertionType, BenchCase
from reliable_agent.config import Settings
from reliable_agent.domain.events import EventType
from reliable_agent.domain.ids import new_id
from reliable_agent.domain.messages import ModelResponse, ToolCall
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
        service = AgentService(
            settings=settings or Settings.from_env(environ={}),
            workspace=workspace,
            provider=build_provider(case),
            events=events,
        )
        try:
            state = service.new_conversation()
            result = await service.ask(case.prompt, state=state, limits=case.limits.to_run_limits())
        finally:
            await service.aclose()

        after = _snapshot(workspace)
        checks = _evaluate(case, result, state, events, before, after)

    return CaseReport(case_id=case.id, checks=checks, result=result)


def _snapshot(root: Path) -> dict[str, str]:
    snapshot: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            snapshot[path.relative_to(root).as_posix()] = digest
    return snapshot


def _evaluate(
    case: BenchCase,
    result: RunResult,
    state: ConversationState,
    events: InMemoryEventSink,
    before: dict[str, str],
    after: dict[str, str],
) -> tuple[CheckResult, ...]:
    tool_names = [
        str(event.attributes.get("tool", "?")) for event in events.of_type(EventType.TOOL_COMPLETED)
    ]
    tool_outputs = [message.content for message in state.messages if message.role == "tool"]
    answer = result.text or ""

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
