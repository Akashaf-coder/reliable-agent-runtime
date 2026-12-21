# Reliable Agent Runtime

一个从零实现的轻量、可靠、可扩展的 Agent Runtime，用于理解 Agent Loop、工具执行、
上下文管理、状态恢复与可观测性。

> **状态：M1–M6 全部完成（2026-12-21）；规范 v0.7；版本 0.6.0**
> M1 九个工单全部关闭：模型—工具闭环、真实 Provider 适配器、CLI、离线 benchmark、受限命令工具，416 个测试；规范 v0.2。
> M2 七个工单全部完成：审批、工具治理、沙箱接口、故障注入与 [docs/security.md](docs/security.md)。
> M3 六个工单全部完成：`ContextEngine`、token 预算与估算器、artifact 存储、根 `AGENTS.md` 加载、确定性结构化摘要与保守降级、长上下文 benchmark。规范 v0.4。
> 里程碑与工单见 [docs/plan.md](docs/plan.md)。

## 文档

发布与复现：[docs/release.md](docs/release.md)。Skills 示例：`examples/skills/release-notes/SKILL.md`（配置 `[skills] enabled=true, trusted=["release-notes"]` 后注入）。

| 文档 | 内容 |
|---|---|
| [docs/project-introduction.md](docs/project-introduction.md) | 详细项目介绍：背景、架构、核心能力、快速开始、限制与扩展 |
| [docs/engineering-spec.md](docs/engineering-spec.md) | 工程规范（需求、契约、验收的单一事实源） |
| [docs/architecture.md](docs/architecture.md) | 分层架构、运行时序、状态机、需求分解矩阵 |
| [docs/plan.md](docs/plan.md) | 里程碑范围承诺、M1 工单拆分、风险登记 |
| [docs/benchmarks.md](docs/benchmarks.md) | benchmark case 格式、断言类型与新增方法 |
| [CHANGELOG.md](CHANGELOG.md) | 版本变更与已知限制 |
| [docs/adr/0001](docs/adr/0001-core-boundaries.md) | 分层、Protocol 归属、`ToolContext` / `PolicyContext` |
| [docs/adr/0002](docs/adr/0002-persistence-and-resume.md) | 状态机、`commit` 事务语义、副作用恢复 |
| [docs/adr/0003](docs/adr/0003-provider-and-validation.md) | Provider 选型、Pydantic 单一来源、流式延后、token 估算 |
| [docs/adr/0004](docs/adr/0004-conversation-concurrency.md) | 会话并发模型：一会话一活跃 run、租约键、fencing |
| [docs/adr/0005](docs/adr/0005-run-termination.md) | 终止原因与 `LIMIT_REACHED` 终态 |
| [docs/adr/0006](docs/adr/0006-approval-protocol.md) | 审批协议：三段式、授权绑定、硬拒绝不可覆盖 |
| [docs/adr/0007](docs/adr/0007-context-compaction.md) | 上下文压缩与记忆模型：预算、artifact、结构化摘要、保守降级 |
| [docs/adr/0008](docs/adr/0008-persistence-and-observability.md) | M4 持久化、恢复与可观测性：SQLite schema/迁移、fencing、checkpoint、resume |
| [AGENTS.md](AGENTS.md) | 在本书库工作的 Agent 规则 |

## 设计要点

- 分层单向依赖：`interfaces → application → infrastructure/domain`，`domain` 仅依赖标准库。
- 工具调用必须经 `Policy` 与 `ToolRegistry`，不存在旁路。
- 每条工具调用有稳定 `tool_call_id`，结果最多一次；预算耗尽时为未执行的调用补"未执行"结果。
- 终止原因是枚举，且唯一决定运行状态（ADR-0005）。
- Provider 专有格式只存在于适配器，核心层只认自有类型；流式尚未实现，调用即报错。

## 快速开始

需要 Python 3.12+ 与 [uv](https://docs.astral.sh/uv/)。解释器版本由 `.python-version` 固定为 3.13。

```bash
uv sync                          # 安装运行时与开发依赖
uv run ruff check .              # lint
uv run ruff format --check .     # 格式检查
uv run mypy src tests            # 静态类型检查
uv run pytest                    # 测试（默认禁止联网）
```

以上五条均在当前提交上通过，证据见 [docs/plan.md](docs/plan.md) §3.3。

## 演示一：确定性重放（不需要密钥、不联网）

```bash
$ uv run rar run --fixture benchmarks/cases/m1_repo_qa.yaml
PASS m1_config_load_order  (termination=final_answer, steps=3, tool_calls=2)
  ✓ allowed_tools_only: 使用了 ['search_text', 'read_file']
  ✓ termination_is: 实际 final_answer，期望 final_answer
  ✓ tool_names: 实际 ['search_text', 'read_file']
  ✓ tool_output_contains: 工具输出包含全部关键内容
  ✓ answer_contains: 答案包含全部关键内容
  ✓ no_file_changes: 工作区未被修改
```

这一条命令跑完的是完整闭环：`FakeProvider` 发起工具调用 → 真实 `search_text` / `read_file`
读 `examples/small_repo` → 结果回填 → 模型给出最终答复。case 会在临时目录里复制 fixture，
因此不会污染仓库（`no_file_changes` 断言守着这一点）。

## 演示二：真实模型（需要密钥，本机未执行）

```bash
export RAR_PROVIDER_BASE_URL=https://api.deepseek.com/v1
export RAR_PROVIDER_MODEL=deepseek-chat
export RAR_PROVIDER_API_KEY=sk-...        # 只从环境变量读，配置文件里不允许出现

uv run rar ask "配置的加载顺序是什么？" -w examples/small_repo --show-events
```

> ⚠️ 这一条**尚未在本机验证**：开发环境没有可用的凭据。适配器的映射、重试与降级路径
> 由 `tests/unit/test_openai_compat.py` 用录制样本覆盖，`tests/contract` 保证它与
> `FakeProvider` 满足同一套契约；但真实端点的响应差异仍需要一次实跑确认。

## 配置

优先级：**默认值 → `reliable-agent.toml` → 环境变量**（后者覆盖前者）。

```toml
[runtime]
max_steps = 12
deadline_seconds = 300

[tools]
read_roots = ["."]
max_output_bytes = 200000
command_allowlist = []        # 空 = 用内置窄白名单（ls/cat/head/tail/wc）

[policy]
allowed_medium_tools = []     # 默认空集：中风险工具一律 fail-closed
```

要启用命令工具，必须**同时**配置这两处（否则加载时报错）：

```toml
[policy]
allowed_medium_tools = ["run_command"]

[tools]
command_allowlist = ["ls", "cat", "wc"]
```

| 环境变量 | 作用 |
|---|---|
| `RAR_PROVIDER_API_KEY` | 密钥（唯一允许的来源） |
| `RAR_PROVIDER_BASE_URL` / `RAR_PROVIDER_MODEL` | 端点与模型名 |
| `RAR_MAX_STEPS` / `RAR_DEADLINE_SECONDS` / `RAR_MAX_TOOL_CALLS` | 预算覆盖 |
| `RAR_MAX_OUTPUT_BYTES` | 单个工具结果上限 |

未知字段、越界数值、配置文件里的 `api_key` 都会**直接报错并指出字段**，不会静默取默认值。

## 已知限制（当前）

完整列表与解释见 [docs/project-introduction.md](docs/project-introduction.md) 与 [docs/release.md](docs/release.md)：

- 真实模型端点 smoke 未在 CI 执行（无密钥）；CI 用 FakeProvider 确定性 benchmark。
- 流式未实现：`ModelProvider.stream()` 显式抛 `NotImplementedError`（ADR-0003）。
- SQLite 持久化默认关闭（`[persistence] enabled=true` / `rar ask --persist` 启用）；`tool_call.call_id` 为全局主键（跨 run 复用需唯一）。
- 未知副作用只停止并标 `WAITING_APPROVAL`，无自动重放/人工解除命令；SQLite 文件含明文会话，脱敏为 best-effort。
- 无容器沙箱；`run_command`/`run_tests` 是同一信任边界，执行仓库代码需审批/预批准。
- `apply_patch` 不支持删除/重命名/二进制，无自动回滚或 git commit；resume 不持久化 workspace 基线。
- MCP / Subagent / FastAPI 不纳入本次 M6 最小范围（后续按需求另开 ADR）。

## 目录

```text
docs/                        工程规范、架构、计划、ADR
src/reliable_agent/domain/        纯领域层（只依赖标准库）
src/reliable_agent/application/   循环、策略、注册表、装配
src/reliable_agent/infrastructure/ Provider、工具、SQLite 持久化、Skills 实现
src/reliable_agent/interfaces/    CLI
src/reliable_agent/benchmarks/    case 模型与离线 runner
benchmarks/cases/            benchmark case（YAML）
examples/small_repo/         演示与 case 用的最小仓库
tests/                       unit / contract / integration / e2e
```
