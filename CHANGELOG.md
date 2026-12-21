# Changelog

本项目的对外可见变更。格式参考 [Keep a Changelog](https://keepachangelog.com/)，
版本号遵循语义化版本；schema 与事件版本独立于包版本。

## [0.6.0] - 2026-12-21（M1–M6 完成）

首次发布说明见 [docs/release.md](docs/release.md)。

## [Unreleased]

### 进行中（M4 规划完成，T1 待开始）

- 审批领域类型：`ApprovalRequest` / `ApprovalDecision` / `ApprovalProvider`，
  `ToolContext` 新增 `approvals` 字段（ADR-0006）。
- 策略升级：固定判定顺序，授权按 `run_id + call_id + args_digest` 绑定；
  硬拒绝（HIGH/CRITICAL/external_write）不可被授权或预批准覆盖。
- 循环审批流程：`WAITING_APPROVAL` 进出、`tool.approval_requested/approved/denied` 事件、
  等待超时与取消、多调用串行；无审批人/超时/审批人异常一律按拒绝处理。
- CLI 交互式审批：`InteractiveApprover`（先提示后读输入，默认拒绝）、`--no-approval`、
  `--approval-timeout` 与 `[policy] approval_timeout_seconds`；中风险工具在有审批人时可逐次确认。
- 工具执行治理：基类级超时、统一错误映射、有限重试（仅无副作用且可重试的错误）、
  `run_command` 在外部取消时也会清理整个进程组。
- 沙箱接口：`Sandbox` 协议、`UnavailableSandbox`；`PolicyContext.sandbox_available` 使用真实探测；
  `[sandbox] required = true` 且不可用时装配阶段显式失败。
- 故障注入测试（审批前/中/后）与 `docs/security.md`（威胁模型、控制、11 条已知限制）。
- M3 设计定稿：ADR-0007（预算、artifact、结构化摘要、保守降级、上下文分层）。
- M3-T1：`ContextBudget` / `PreparedContext` / `TokenEstimator` 类型，`heuristic-v1` 估算器，`[context]` 配置。
- M3-T2：内容寻址 artifact 存储（`FileArtifactStore` / `InMemoryArtifactStore`）。
- M3-T3：项目指令加载（workspace 根 `AGENTS.md`、来源/sha256/大小上限、越界符号链接拒绝）。
- M3-T4：`DefaultContextEngine` 接入循环：分层组装、预算估算含工具 schema、工具输出裁剪到 artifact、`context.compacted` 事件。
- M3-T5：确定性结构化摘要（`structured-v1`）、锚点与最近窗口保留、保守降级、`omitted_message_ids` 记录、运行状态注入。
- M3-T6：长上下文 benchmark（`m3_long_context_retention`）、4 类上下文断言与 `context:` 指标行、规范 v0.4。
- M4 设计定稿：ADR-0008（SQLite schema v1 与迁移、holder 显式 fencing 的 Persistence v0.5、loop checkpoint、resume/未知副作用分类、脱敏查看器、崩溃点故障注入矩阵）。
- M4-T1：`Persistence` 协议 v0.5、`ClaimOutcome`/`ClaimResult`、持久化错误类型（`VersionConflict`/`SchemaVersionError`/`PersistentStateError`）。
- M4-T2：SQLite schema v1（8 表 + 索引）、`schema_migrations` 向前迁移、`SchemaVersionError` 版本拒绝、WAL/foreign_keys/busy_timeout、迁移失败回滚。
- M4-T3：`SqlitePersistence` 核心（原子 commit + 版本冲突 + 租约 fencing、load、append_events、租约底层读写）。
- M4-T4：`SqliteConversationGuard`（TTL + 后台心跳续租 + fail-closed）、tool claim/complete/reclaim 状态机、审批记录存取（approval 表）。
- M4-T5：`DefaultAgentLoop` 可选 `persistence`：事件缓冲 + checkpoint（模型/工具意图、结果、审批、终态）、claim → execute → complete、审批记录落库、`LeaseLostError` 向上抛；`ToolRegistry.preflight` 只读策略判定。
- M4-T6：`resume_conversation` 与 `DefaultAgentLoop.resume()`；未完成调用分类（已终态复用、只读 reclaim 重试、有副作用未知 → `UNKNOWN_OUTCOME` + `WAITING_APPROVAL` 不重放）；`rar ask --persist` / `rar resume`；`lookup_claim`；持久化配置默认关闭/可启用。
- M4-T7：事件属性脱敏/截断（`redact_event`、`RedactingEventSink`、持久化边界再次脱敏）；只读 `RunViewer`；`rar runs list` / `rar runs show`（`--json`）。
- M4-T8：崩溃点故障注入（9 条：模型前后、claim/执行/complete、审批后、compaction 后）、规范 v0.5、关闭 M4。
- M6：Skills 只读 markdown 技能加载（`Skill`/`FileSkillLoader`/`SkillsInstructionsLoader`）、版本与 sha256、显式 trusted 信任边界、动态重载、`[skills]` 配置；规范 v0.7 与发布文档；MCP/Subagent/FastAPI 不纳入。
- M5：Coding Agent 最小闭环——`apply_patch`（unified diff + WorkspaceGuard/Git 保护 + 原子写）、`run_tests`（受限 pytest）、plan 模式、CLI 真实 diff/测试结果、3 个 coding benchmark（bug fix/small feature/refactor）；规范 v0.6。

### 计划中

- M3：ContextEngine、工具输出裁剪与 artifact 化、`AGENTS.md` 根目录加载、确定性结构化摘要（ADR-0007）。
- M4：SQLite 持久化、`commit()` 事务、租约与 fencing、resume。
- M6：Skills、MCP、subagent、发布材料。

## [0.1.0] — 2026-11-16

M1「最小可运行 Runtime」功能面完成。本版本只用于内部验证，不发布到包索引。

### 新增

- 领域层：`Message` / `ToolCall` / `ModelResponse` / `ToolResult` / `RuntimeEvent` /
  `ConversationState` 与 `RunStatus` 状态机，全部带构造期校验。
- 错误分类：与工程规范 §7.3 一一对应的 `ErrorCode`，以及 `ToolError`、`ProviderError`。
- Provider：`ModelProvider` 协议、可控的 `FakeProvider`（剧本、故障注入、请求录制）、
  OpenAI-compatible 适配器（httpx，无供应商 SDK，有限重试）。
- 工具：策略门控的 `InMemoryToolRegistry`、`read_file`、`search_text`、
  受限 `run_command`（白名单 + 进程组清理）。
- 循环：确定性 `DefaultAgentLoop`，支持步骤/工具次数/超时预算、协作式与任务级取消。
- 会话并发：`ConversationGuard`，同一会话只允许一个活跃 run。
- CLI：`rar ask`、`rar run --fixture`；配置支持 TOML + 环境变量覆盖。
- 评测：离线 benchmark runner 与首个 case，5 类基于证据的断言。
- 文档：工程规范 v0.2、架构与需求分解、ADR-0001…0005、benchmark 格式说明。

### 变更（相对规范 v0.1）

- 运行状态新增 `LIMIT_REACHED`，终止原因与状态一一对应（ADR-0005）。
- 会话租约键由 `run_id` 改为 `conversation_id`，TTL 300s，提交时事务内 fencing（ADR-0004）。
- `Persistence.save` + `append_event` 收敛为单次 `commit(state, expected_version, events)`（ADR-0002）。
- `ToolResult.status` 新增 `unknown_outcome`，仅恢复流程可写（ADR-0002）。
- 流式延后：`ModelProvider.stream()` 显式抛 `NotImplementedError`（ADR-0003）。
- 校验栈确定为 Pydantic v2 单一来源、类型检查确定为 mypy（ADR-0003）。

### 已知限制

- 真实模型的 `rar ask` 未在本机验证（无可用凭据）；CLI 路径由 e2e 测试用 FakeProvider 覆盖。
- 流式、审批、持久化、上下文压缩均未实现，分别属于 M2/M3/M4。
- `run_command` 不是沙箱：参数守卫拒绝绝对路径与 `..`，但工作区内指向外部的符号链接仍可能被读到。
- 写工具（patch、apply）未实现，属于 M5。

[Unreleased]: https://github.com/Akashaf-coder/reliable-agent-runtime/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Akashaf-coder/reliable-agent-runtime/releases/tag/v0.1.0
