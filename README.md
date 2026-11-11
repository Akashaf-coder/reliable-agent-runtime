# Reliable Agent Runtime

一个从零实现的轻量、可靠、可扩展的 Agent Runtime，用于理解 Agent Loop、工具执行、上下文管理、状态恢复与可观测性。

> **状态：M1 / T1 已完成（2026-11-11）**
> 工具链、CI 与文档体系可用，业务代码（Agent Loop、Provider、工具）尚未开始。
> 里程碑与工单见 [docs/plan.md](docs/plan.md)，下一个工单是 T2（领域类型与错误协议）。

## 文档

| 文档 | 内容 |
|---|---|
| [docs/engineering-spec.md](docs/engineering-spec.md) | 工程规范（需求、契约、验收的单一事实源） |
| [docs/plan.md](docs/plan.md) | 里程碑范围承诺、M1 工单拆分、风险登记 |
| [docs/adr/0001](docs/adr/0001-core-boundaries.md) | 分层、Protocol 归属、`ToolContext` / `PolicyContext` |
| [docs/adr/0002](docs/adr/0002-persistence-and-resume.md) | 状态机、`commit` 事务语义、副作用恢复 |
| [docs/adr/0003](docs/adr/0003-provider-and-validation.md) | Provider 选型、Pydantic 单一来源、流式延后、token 估算 |
| [AGENTS.md](AGENTS.md) | 在本书库工作的 Agent 规则 |

## 设计要点

- 分层单向依赖：`interfaces → application → infrastructure/domain`，`domain` 仅依赖标准库。
- 工具调用必须经 Policy 与 `ToolRegistry`，不存在旁路。
- 每条工具调用有稳定 `tool_call_id`，结果最多一次；未知结果转人工，不自动重放。
- Provider 专有格式只存在于适配器，核心层只认自有类型。

## 快速开始

需要 Python 3.12+ 与 [uv](https://docs.astral.sh/uv/)。解释器版本由 `.python-version` 固定为 3.13。

```bash
uv sync                          # 安装运行时与开发依赖（含 lockfile 校验）
uv run ruff check .              # lint
uv run ruff format --check .     # 格式检查
uv run mypy src tests            # 静态类型检查
uv run pytest                    # 测试
```

当前以上五条命令均通过（T1 交付证据见 [docs/plan.md](docs/plan.md) §3.3）。
`rar` 命令行入口在 T8（CLI 工单）交付后可用。
