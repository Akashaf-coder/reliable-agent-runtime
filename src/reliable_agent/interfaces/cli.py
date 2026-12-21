"""命令行入口：只做参数解析与输出，装配逻辑在 `application/services.py`。

两个命令：

- `rar ask "<问题>"`：真实模型 + 真实只读工具，跑一次完整闭环。
- `rar run --fixture <case>`：用 FakeProvider 确定性重放一个 benchmark case。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import NoReturn

import typer

from reliable_agent.application.approvers import DenyAllApprover, InteractiveApprover
from reliable_agent.application.event_sinks import InMemoryEventSink
from reliable_agent.application.resume import ResumeOutcome
from reliable_agent.application.run_viewer import (
    RunViewer,
    render_detail,
    render_summary,
)
from reliable_agent.application.services import AgentService, format_event
from reliable_agent.benchmarks.case import load_case
from reliable_agent.benchmarks.runner import run_case
from reliable_agent.config import ConfigError, Settings
from reliable_agent.domain.errors import DomainError
from reliable_agent.domain.protocols import ApprovalProvider
from reliable_agent.domain.redaction import redact_event
from reliable_agent.domain.state import RunLimits, RunResult, RunTermination

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Reliable Agent Runtime：模型—工具闭环的最小实现。",
)


def _fail(message: str, code: int = 2) -> NoReturn:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(code)


def _load_settings(config: Path | None) -> Settings:
    try:
        return Settings.load(config, search_cwd=None if config is not None else Path.cwd())
    except ConfigError as exc:
        _fail(f"配置错误：{exc}")


def _service(
    settings: Settings,
    workspace: Path,
    events: InMemoryEventSink,
    approver: ApprovalProvider | None = None,
) -> AgentService:
    """可替换的装配点：测试在这里注入 FakeProvider。"""
    return AgentService(settings=settings, workspace=workspace, events=events, approver=approver)


async def _ask_once(service: AgentService, question: str, limits: RunLimits) -> RunResult:
    try:
        return await service.ask(question, limits=limits)
    finally:
        await service.aclose()


def _echo_result(result: RunResult) -> None:
    typer.echo(result.text if result.text is not None else "（模型没有返回文本）")
    typer.echo("")
    typer.echo(
        f"终止原因: {result.termination.value}  步骤: {result.steps}  工具调用: {result.tool_calls}"
    )
    typer.echo(f"会话: {result.conversation_id}  run: {result.run_id}")
    if result.error_code is not None:
        typer.secho(f"错误: {result.error_code.value} {result.error_message or ''}", err=True)


def _echo_coding_artifacts(service: AgentService) -> None:
    diff = service.last_workspace_diff()
    if diff:
        typer.echo("")
        typer.echo("变更 diff:")
        typer.echo(diff.rstrip())
    tests = service.last_test_results()
    if tests:
        typer.echo("")
        typer.echo("测试结果:")
        for item in tests:
            typer.echo(
                f"  call={item['call_id']} passed={item['passed']} exit_code={item['exit_code']}"
            )
            output = str(item.get("output", "")).strip()
            if output:
                typer.echo("  " + output[-2000:].replace("\n", "\n  "))


def _echo_events(events: InMemoryEventSink) -> None:
    typer.echo("")
    typer.echo("事件:")
    for event in events.events:
        # 显示前也脱敏：某个 sink 可能未包装 RedactingEventSink。
        typer.echo(f"  {format_event(redact_event(event))}")


def _viewer_path(settings: Settings, workspace: Path) -> Path:
    path = Path(settings.persistence.path)
    if not path.is_absolute():
        path = workspace / path
    return path.resolve()


runs_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="查看 SQLite 中持久化的运行记录（只读，不修改状态）。",
)
app.add_typer(runs_app, name="runs")


@runs_app.command("list")
def runs_list(
    workspace: Path = typer.Option(
        Path(), "--workspace", "-w", help="工作区（解析 persistence.path）"
    ),
    config: Path | None = typer.Option(None, "--config", help="配置文件路径"),
    limit: int = typer.Option(20, "--limit", min=1, help="最多列出多少条"),
    json_output: bool = typer.Option(False, "--json", help="输出机器可读 JSON"),
) -> None:
    """列出最近的持久化运行摘要。"""
    settings = _load_settings(config)
    viewer = RunViewer(_viewer_path(settings, workspace))
    try:
        summaries = asyncio.run(viewer.list_runs(limit=limit))
    except (DomainError, ValueError) as exc:
        _fail(f"读取运行记录失败：{exc}")
    if json_output:
        typer.echo(
            json.dumps(
                {"runs": [summary.to_dict() for summary in summaries]},
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    if not summaries:
        typer.echo("没有运行记录。")
        return
    for summary in summaries:
        typer.echo(render_summary(summary))


@runs_app.command("show")
def runs_show(
    identifier: str = typer.Argument(..., help="conversation_id 或 run_id"),
    workspace: Path = typer.Option(
        Path(), "--workspace", "-w", help="工作区（解析 persistence.path）"
    ),
    config: Path | None = typer.Option(None, "--config", help="配置文件路径"),
    json_output: bool = typer.Option(False, "--json", help="输出机器可读 JSON"),
) -> None:
    """按时间线显示一个运行的步骤、耗时、审批与压缩记录。"""
    settings = _load_settings(config)
    viewer = RunViewer(_viewer_path(settings, workspace))
    try:
        detail = asyncio.run(viewer.get_run(identifier))
    except DomainError as exc:
        _fail(f"读取运行记录失败：{exc}")
    if json_output:
        typer.echo(json.dumps(detail.to_dict(), ensure_ascii=False, indent=2))
    else:
        typer.echo(render_detail(detail))


@app.command()
def ask(
    question: str = typer.Argument(..., help="要问的问题"),
    workspace: Path = typer.Option(Path(), "--workspace", "-w", help="要分析的工作区"),
    config: Path | None = typer.Option(None, "--config", help="配置文件路径"),
    max_steps: int | None = typer.Option(None, "--max-steps", min=1, help="覆盖最大步数"),
    show_events: bool = typer.Option(False, "--show-events", help="打印事件时间线"),
    no_approval: bool = typer.Option(
        False,
        "--no-approval",
        help="不进入交互审批：中风险工具一律按拒绝处理（非交互环境用）",
    ),
    approval_timeout: float | None = typer.Option(
        None, "--approval-timeout", min=0.1, help="单次审批等待上限（秒），覆盖配置"
    ),
    persist: bool = typer.Option(
        False, "--persist", help="启用 SQLite 持久化（可用 rar resume 恢复本次会话）"
    ),
    plan: bool = typer.Option(
        False, "--plan", help="只读计划模式：只注册只读工具，不提供写/命令工具"
    ),
) -> None:
    """用真实模型回答一个问题。"""
    settings = _load_settings(config)
    if persist:
        settings.persistence.enabled = True
    if plan:
        settings.coding.mode = "plan"
    if approval_timeout is not None:
        settings.policy.approval_timeout_seconds = approval_timeout
    approver: ApprovalProvider = DenyAllApprover() if no_approval else InteractiveApprover()
    limits = settings.limits()
    if max_steps is not None:
        limits = RunLimits(
            max_steps=max_steps,
            deadline_seconds=limits.deadline_seconds,
            max_tool_calls=limits.max_tool_calls,
        )

    events = InMemoryEventSink()
    try:
        service = _service(settings, workspace, events, approver)
    except ConfigError as exc:
        _fail(f"配置错误：{exc}")

    try:
        result = asyncio.run(_ask_once(service, question, limits))
    except ConfigError as exc:
        _fail(f"配置错误：{exc}")

    _echo_result(result)
    _echo_coding_artifacts(service)

    if show_events:
        _echo_events(events)

    if result.termination is not RunTermination.FINAL_ANSWER:
        raise typer.Exit(1)


@app.command()
def resume(
    conversation_id: str = typer.Argument(..., help="要从 SQLite 恢复的会话 ID"),
    workspace: Path = typer.Option(Path(), "--workspace", "-w", help="要分析的工作区"),
    config: Path | None = typer.Option(None, "--config", help="配置文件路径"),
    max_steps: int | None = typer.Option(None, "--max-steps", min=1, help="覆盖最大步数"),
    show_events: bool = typer.Option(False, "--show-events", help="打印事件时间线"),
    no_approval: bool = typer.Option(
        False,
        "--no-approval",
        help="不进入交互审批：中风险工具一律按拒绝处理（非交互环境用）",
    ),
    approval_timeout: float | None = typer.Option(
        None, "--approval-timeout", min=0.1, help="单次审批等待上限（秒），覆盖配置"
    ),
) -> None:
    """从 SQLite 恢复一个因崩溃/中断未结束的会话（M4-T6）。

    结果未知的副作用调用不会被自动重放；该情况下退出码为 2 并提示需要人工处理。
    """
    settings = _load_settings(config)
    settings.persistence.enabled = True
    if approval_timeout is not None:
        settings.policy.approval_timeout_seconds = approval_timeout
    approver: ApprovalProvider = DenyAllApprover() if no_approval else InteractiveApprover()
    limits = settings.limits()
    if max_steps is not None:
        limits = RunLimits(
            max_steps=max_steps,
            deadline_seconds=limits.deadline_seconds,
            max_tool_calls=limits.max_tool_calls,
        )

    events = InMemoryEventSink()
    try:
        service = _service(settings, workspace, events, approver)
    except ConfigError as exc:
        _fail(f"配置错误：{exc}")

    async def _resume_once() -> ResumeOutcome:
        try:
            return await service.resume(conversation_id, limits=limits)
        finally:
            await service.aclose()

    try:
        outcome = asyncio.run(_resume_once())
    except (ConfigError, DomainError) as exc:
        _fail(f"恢复失败：{exc}")

    if outcome.manual_intervention_required:
        typer.secho(
            "需要人工处理：检测到结果未知的副作用调用（不会自动重放）",
            fg=typer.colors.YELLOW,
            err=True,
        )
        typer.echo("unknown_outcome_calls: " + ", ".join(outcome.unknown_outcome_call_ids))
        typer.echo(f"会话状态: {outcome.state.status.value}")
        if show_events:
            _echo_events(events)
        raise typer.Exit(2)

    if outcome.result is None:
        _fail("恢复未返回结果")
    _echo_result(outcome.result)
    _echo_coding_artifacts(service)
    if show_events:
        _echo_events(events)
    if outcome.result.termination is not RunTermination.FINAL_ANSWER:
        raise typer.Exit(1)


@app.command("run")
def run_fixture(
    fixture: Path = typer.Option(
        ..., "--fixture", exists=True, dir_okay=False, help="benchmark case 的 YAML 路径"
    ),
    repo_root: Path = typer.Option(Path(), "--repo-root", help="解析 fixture 相对路径的根目录"),
    config: Path | None = typer.Option(None, "--config", help="配置文件路径"),
) -> None:
    """确定性重放一个 benchmark case（不联网、不需要密钥）。"""
    settings = _load_settings(config)
    try:
        case = load_case(fixture)
        report = asyncio.run(run_case(case, repo_root=repo_root, settings=settings))
    except (ValueError, ConfigError) as exc:
        _fail(f"case 执行失败：{exc}")

    typer.echo(report.render())
    raise typer.Exit(0 if report.passed else 1)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
