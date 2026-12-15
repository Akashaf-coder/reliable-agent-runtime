"""命令行入口：只做参数解析与输出，装配逻辑在 `application/services.py`。

两个命令：

- `rar ask "<问题>"`：真实模型 + 真实只读工具，跑一次完整闭环。
- `rar run --fixture <case>`：用 FakeProvider 确定性重放一个 benchmark case。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import NoReturn

import typer

from reliable_agent.application.approvers import DenyAllApprover, InteractiveApprover
from reliable_agent.application.event_sinks import InMemoryEventSink
from reliable_agent.application.services import AgentService, format_event
from reliable_agent.benchmarks.case import load_case
from reliable_agent.benchmarks.runner import run_case
from reliable_agent.config import ConfigError, Settings
from reliable_agent.domain.protocols import ApprovalProvider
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
) -> None:
    """用真实模型回答一个问题。"""
    settings = _load_settings(config)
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

    typer.echo(result.text if result.text is not None else "（模型没有返回文本）")
    typer.echo("")
    typer.echo(
        f"终止原因: {result.termination.value}  步骤: {result.steps}  工具调用: {result.tool_calls}"
    )
    if result.error_code is not None:
        typer.secho(f"错误: {result.error_code.value} {result.error_message or ''}", err=True)

    if show_events:
        typer.echo("")
        typer.echo("事件:")
        for event in events.events:
            typer.echo(f"  {format_event(event)}")

    if result.termination is not RunTermination.FINAL_ANSWER:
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
