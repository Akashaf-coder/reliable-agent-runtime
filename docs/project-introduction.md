# Reliable Agent Runtime 项目介绍

> **版本**：0.6.0　**工程规范**：v0.7　**状态**：M1–M6 全部完成（2026-12-21）　**测试**：771 passed
>
> **仓库**：<https://github.com/Akashaf-coder/reliable-agent-runtime>（私有）

## 1. 一句话介绍

Reliable Agent Runtime 是一个**从零实现、轻量、可审计、可恢复**的 Agent Runtime。
它把"模型—工具—上下文—状态"之间的契约显式写下来：模型只能通过受控的 ToolRegistry 调用工具，
工具执行先经过 Policy 与审批，上下文有明确 token 预算与可追溯的压缩产物，运行状态可 checkpoint 到
SQLite、可跨进程恢复，并在恢复时拒绝自动重放结果未知的副作用调用。

项目面向 **Python 3.12+**（仓库 `.python-version` 固定 3.13），使用 `uv` 管理环境；运行时代码只依赖
`httpx`、`pydantic`、`pyyaml`、`typer`，其余均为标准库。

## 2. 项目解决什么问题

一个能跑的 Agent demo 通常只需要几十行 `while` 循环；但要把它变成可依赖的运行时，至少会遇到下面这些问题：

| 问题 | 本项目给出的回答 |
|---|---|
| 模型调了未知工具/越权工具怎么办？ | 所有工具调用必须经过 `ToolRegistry.invoke` → `Policy`；未知工具不执行，高风险/外部写硬拒绝 |
| 模型想调用有副作用的操作，谁来同意？ | 三段式审批：`REQUIRE_APPROVAL` → WAITING_APPROVAL → 人工 decision；授权绑定 run + call + 参数摘要，不可越权、不可覆盖 |
| 工具超时、卡死、重试会留下孤儿进程吗？ | 统一超时；仅 `side_effect=none` 且 `retryable` 的错误有限重试；`run_command` 取消/超时清理整个进程组 |
| 工具输出把上下文撑爆怎么办？ | 可替换的 `TokenEstimator` + 硬预算；工具输出裁剪进 artifact；确定性结构化摘要、锚点保留、保守降级 |
| 进程崩溃后状态在哪？ | SQLite checkpoint（状态+消息+事件+claim+审批）；`commit` 事务内版本与租约 fencing |
| 崩溃时工具到底执行了没有？ | claim → execute → complete 状态机；`UNKNOWN_OUTCOME` 转人工，绝不自动重放 |
| 怎么看到 Agent 做了什么？ | 结构化事件、脱敏、`rar runs list/show` 时间线；compaction manifest 可追溯 |
| 怎么让 Agent 安全改代码？ | `apply_patch` + `run_tests` + WorkspaceGuard/Git 状态保护 + plan 模式；测试失败反馈在有限步骤内修复 |
| 怎么扩展项目知识/指令而不改核心循环？ | 根 `AGENTS.md` 与 Skills（只读 markdown；显式 trusted 才注入）通过上下文装配接入 |

## 3. 设计原则

1. **契约先行**：核心行为、状态机、审批协议、持久化/恢复语义、上下文压缩都先写 ADR（0001–0010），
   再由实现与测试验证；`docs/engineering-spec.md` 是需求、契约与验收的单一事实源。
2. **分层单向依赖**：`domain` 只依赖标准库；`application` 编排用例；`infrastructure` 实现协议；
   `interfaces` 只做参数解析与输出。领域纯度由 AST 测试守卫。
3. **失败显式，不静默降级**：预算不足抛 `ContextBudgetExceeded`；无审批人/超时/审批异常按拒绝；
   沙箱要求但不可用时装配阶段报错；SQLite schema 版本过高拒绝加载。
4. **默认安全（fail-closed）**：中风险工具默认不注册/需审批；`run_command` 默认不暴露；
   Skills 默认关闭且只有 trusted 才注入；配置未知字段、非法值直接报错。
5. **可替换的协议边界**：`ModelProvider`、`ToolRegistry`、`Policy`、`Persistence`、`Summarizer`、
   `TokenEstimator`、`ContextEngine`、`ArtifactStore` 都是 `Protocol`，实现可替换、可测试。
6. **可验证**：CI 跑 lint、format、严格 mypy 与全量测试；默认禁止网络；benchmark 为确定性、离线可复现；
   另有审批/崩溃点故障注入测试。

## 4. 当前完成状态

| 里程碑 | 主题 | 关键交付 |
|---|---|---|
| M1 | 最小可运行 Runtime | 领域类型与状态机、Fake/OpenAI-compatible Provider、AgentLoop、ToolRegistry、`read_file`/`search_text`/受限 `run_command`、CLI、benchmark 种子（416 tests，规范 v0.2） |
| M2 | 可靠工具执行 | 审批协议与交互式审批、固定 Policy 顺序、超时/有限重试/取消清理、沙箱接口与显式降级、审批故障注入、`docs/security.md`（规范 v0.3） |
| M3 | 上下文工程 | `ContextEngine`、`heuristic-v1` token 估算器、`[context]` 预算配置、artifact 存储、根 `AGENTS.md`、结构化摘要/锚点/保守降级、长上下文 benchmark（规范 v0.4） |
| M4 | 状态恢复与可观测性 | SQLite schema/迁移、`SqlitePersistence`（holder fencing、版本校验）、`SqliteConversationGuard` 租约/心跳、tool claim/dedup、审批记录、Loop checkpoint、resume、未知副作用人工处理、事件脱敏、`rar runs` 查看器、崩溃点故障注入（规范 v0.5） |
| M5 | Coding Agent 最小闭环 | `apply_patch`、`run_tests`、WorkspaceGuard/Git 状态保护、真实 diff 报告、plan/execute 模式、测试反馈循环、三类 coding benchmark（规范 v0.6） |
| M6 | Skills 与发布 | 只读 markdown Skills、版本/sha256、trusted 信任边界、动态注入、规范 v0.7、发布与复现文档、版本 0.6.0 |

当前最终门禁：`ruff check`、`ruff format --check`、`mypy src tests`、`pytest` 全绿；771 个测试通过；
CI 在最近一次 main push 上成功。

## 5. 架构总览

### 5.1 分层

```text
interfaces/        CLI（rar ask / resume / run / runs）
       │
application/       AgentLoop、ContextEngine、Policy、ToolRegistry、Resume、RunViewer、Service 装配
       │
domain/            Message、ToolCall、ToolResult、State、Approval、Events、Protocols、Skill（仅标准库）
       │
infrastructure/    SQLite persistence、Providers、Tools、Artifacts、Instructions、Skills、Sandbox
```

| 目录 | 作用 | 代表模块 |
|---|---|---|
| `domain/` | 纯数据、状态机、错误/事件/协议 | `state.py`、`messages.py`、`tools.py`、`protocols.py`、`persistence.py`、`context_engine.py`、`redaction.py`、`skills.py` |
| `application/` | 编排、用例与协议默认实现 | `agent_loop.py`、`tool_registry.py`、`policy.py`、`context_engine.py`、`summarizer.py`、`token_estimator.py`、`resume.py`、`run_viewer.py`、`services.py` |
| `infrastructure/` | 具体 I/O 与适配器 | `persistence/{schema,database,sqlite,guard}.py`、`providers/`、`tools/`、`artifacts/`、`instructions.py`、`skills.py`、`sandbox/` |
| `interfaces/` | CLI 入口 | `cli.py` |
| `benchmarks/` | benchmark case 模型与 runner | `case.py`、`runner.py` |
| `config.py` | Pydantic 配置（TOML + 环境变量） | 默认值/校验/安全密钥规则 |

架构示意图：[docs/architecture-overview.png](architecture-overview.png)。

### 5.2 一次运行的主流程

1. `Config` 通过 Pydantic 校验（TOML → 环境变量覆盖）；密钥只从 `RAR_PROVIDER_API_KEY` 读取。
2. `AgentService` 装配 Provider、工具注册表（Policy/Sandbox）、ContextEngine、Guard 与可选 Persistence。
3. `DefaultAgentLoop.run(state, limits)`：
   - 先通过 `ConversationGuard` 获取会话租约（启用 SQLite 时是带 TTL/心跳的 `SqliteConversationGuard`）；
   - 运行开始写 `run.started`；循环 `begin_step` → `ContextEngine.prepare` → `provider.complete`；
   - 模型返回工具调用 → `ToolRegistry.preflight` 只读策略判定 → claim → 执行 → complete → 写回 tool 消息；
   - 上下文超预算时裁剪/摘要/降级并在循环里写 `context.compacted` 事件；
   - 终止时 `RunTermination` 唯一决定 `RunStatus` 并入终态 checkpoint。
4. 启用持久化时，事件缓冲与状态在定义好的 checkpoint 点原子 `commit`；失败/取消也有终态 checkpoint。
5. 进程崩溃后可通过 `resume_conversation()` / `rar resume` 恢复；未知副作用不会被自动重放。

### 5.3 两个关键状态机

**RunStatus**

```text
CREATED ─▶ RUNNING ─▶ COMPLETED
             │ ├────▶ LIMIT_REACHED
             │ ├────▶ FAILED
             │ ├────▶ CANCELLED
             └──────▶ WAITING_APPROVAL ─▶ RUNNING
```

`RunTermination` 与终态一一映射；终态不可重新进入 RUNNING（`RUNNING -> RUNNING` 只用于崩溃恢复）。

**ToolCallState / claim**

```text
PROPOSED → APPROVAL_PENDING → APPROVED → CLAIMED → RUNNING → SUCCEEDED / FAILED / CANCELLED / UNKNOWN_OUTCOME
                                              └─ 重复 claim → ALREADY_CLAIMED
```

`UNKNOWN_OUTCOME` 只能由恢复流程写入，工具实现不得返回。

## 6. 核心能力详解

### 6.1 确定性 Agent Loop 与终止语义

- 显式 `RunLimits`：`max_steps`、`deadline_seconds`、`max_tool_calls`；耗尽对应 `LIMIT_REACHED`
  （不是异常失败）。
- `RunTermination` 唯一决定运行状态；`FAILED` 必带 `error_code`，其他终止不得带 error code。
- 每条工具调用必须有对应 tool 消息；预算耗尽时补一条明确写"未执行"的合成结果，不留悬空调用。
- 每次外部调用前写意图事件、后写结果事件；事件写入失败不改变业务结果。
- Provider 异常映射为结构化终止；取消传播 `CancelledError` 并尝试写终态 checkpoint。
- 事件类型包括 `run.started/resumed/completed/limit_reached/failed/cancelled`、`step.started`、
  `model.requested/responded`、`tool.proposed/approval_requested/approved/denied/claimed/completed/unknown_outcome`、
  `policy.evaluated`、`context.compacted`。

### 6.2 Policy 与审批

`StaticRiskPolicy` 使用固定判定顺序（不允许调换）：

1. `HIGH` / `CRITICAL` 风险 → 硬拒绝（审批不能覆盖）；
2. `SideEffect.EXTERNAL_WRITE` → 硬拒绝；
3. `MEDIUM` 风险或 `LOCAL_WRITE`：已有匹配授权 → 允许；配置预批准 → 允许；否则要求审批；
4. `LOW` 且无副作用 → 允许。

审批协议（ADR-0006）：

- `Approval` 绑定 `run_id + tool_call_id + args_digest + scope`；参数变化即授权失效。
- 审批等待进入 `WAITING_APPROVAL`；无审批人、超时、审批人异常都按拒绝处理（fail-closed）。
- 批准后才执行工具；事件里只记录参数摘要前缀，不记录原始参数。
- 实现：`ScriptedApprover`（测试/benchmark）、`InteractiveApprover`（CLI，先提示后读 y/N）、
  `DenyAllApprover`（非交互默认，`--no-approval`）；启用持久化后批准的 `Approval` 写入 approval 表，
  resume 时直接加载复用。

### 6.3 工具面与执行治理

| 工具 | risk / side_effect | 能力 |
|---|---|---|
| `read_file` | LOW / NONE | 读读根内 UTF-8 文本，可按行截取；越界、符号链接逃逸、敏感文件拒绝 |
| `search_text` | LOW / NONE | 在允许读根内搜索，结果有界 |
| `run_command` | MEDIUM / LOCAL_WRITE | 无 shell 的 argv 数组；命令白名单；参数禁止绝对路径/`..`；进程组清理；环境变量白名单 |
| `apply_patch` | MEDIUM / LOCAL_WRITE | unified diff 修改/新建普通文本；精确 context；全量校验后原子写/回滚；路径/敏感/符号链接边界 |
| `run_tests` | MEDIUM / LOCAL_WRITE | 配置 `test_command` + 相对 targets；复用 `RunCommandTool`；失败返回 exit_code 与输出 |

通用治理（`DeclaredTool` + `ToolRuntimeConfig`）：

- Pydantic 参数模型同时生成给模型看的 schema 并做运行时校验（单一来源）。
- 基类级超时（并受运行 deadline 限制）、结构化错误归一、输出大小上限/截断。
- 仅 `side_effect=none` 且错误标记 retryable 的工具做有限重试（默认最多 1 次、指数退避、可配置上限 5）。
- `run_command` 以独立进程组启动，超时/取消/异常时 killpg 整组，避免孤儿进程。
- 中风险工具只有在配置预批准或存在审批人时才注册，避免向模型暴露"必然被拒"的工具。
- 沙箱目前只有 `Sandbox` 协议 + `UnavailableSandbox`（probe 恒 False）；`[sandbox] required=true`
  且不可用时装配阶段显式失败——不伪装隔离。

### 6.4 上下文工程（ContextEngine）

- **预算**：`ContextBudget(max_input_tokens, reserved_output_tokens, safety_margin_tokens)`，
  可用输入 = 三者相减；默认 `[context]` 最大输入 128000 / 预留输出 2048 / 安全边际 512；
  另有 `max_tool_output_tokens=2000`、`keep_recent_messages=6`。
- **估算器**：默认 `HeuristicTokenEstimator`（`heuristic-v1`），ASCII 字符/4 + 非 ASCII 字符/1.5 向上取整，
  每条消息 +4 token 固定开销；manifest 明确标 `is_estimate=true`，不冒充真实 usage。
- **组装顺序**：runtime 指令 → 项目指令（根 `AGENTS.md` / trusted Skills，带 source/sha256 元数据）→
  `run_state`（facts/pending_approval/summary）→ 会话消息；工具 schema 也计入预算。
- **工具输出裁剪**：单条超过 `max_tool_output_tokens` 即裁剪；整体超预算时按估算从大到小裁剪剩余工具消息；
  原文写入内容寻址 `ArtifactStore`（`artifact:<sha256>`，文件实现原子写入），消息只保留首尾片段 + 引用。
- **结构化摘要**（`DeterministicSummarizer`，`structured-v1`）：裁剪后仍超预算时，摘要旧消息；字段为
  `goal / completed / files_changed / decisions / open_issues / failed_attempts / next_step / pending_calls`，
  只从消息、facts、工具参数与错误结果提取，不编造。
- **锚点**：最后一条 user 消息（当前目标）、未完成的 assistant 工具调用及其后续、最近工具错误所在组、
  最近窗口（整组保留，不拆调用对）、facts / pending_approval；缺失信息的字段为空。
- **保守降级**：摘要异常/返回类型错误/摘要后仍放不下 → `degraded=true` 与 `degradation_reason`，
  保留锚点与尽可能新的完整消息，被省略的消息 id 记入 `omitted_message_ids`；连锚点都放不下时抛
  `ContextBudgetExceeded`（显式失败，不静默丢消息）。
- **纯函数**：`prepare()` 只读 `state.messages`，不改状态、不写事件；由循环在压缩发生时写
  `context.compacted`（只带 manifest，不带原文）。
- **项目指令**：只从 workspace 根受信 `AGENTS.md` 加载；缺失返回 None；越界符号链接、目录、超大小上限、
  非 UTF-8 显式报错；嵌套 `AGENTS.md` 不在范围。
- **Skills**：见 §6.8。

### 6.5 持久化、租约与恢复

**SQLite schema v1**（`schema_migrations` + 8 张业务表）：

| 表 | 用途 |
|---|---|
| `conversation` | 会话当前 run 指针、时间戳 |
| `run_state` | run 状态、step、pending_approval、summary、facts JSON、乐观版本 `version` |
| `message` | 会话消息（按 conversation + seq 排序；commit 整表替换） |
| `event` | 结构化事件（seq 自增；attributes 脱敏后 JSON） |
| `tool_call` | claim/执行/结果状态机与 attempts、result_json |
| `approval` | 已批准的 Approval grant |
| `conversation_turn_lease` | 会话租约 holder / acquired_at / expires_at |
| `schema_migrations` | 向前迁移版本与应用时间 |

- 使用标准库 `sqlite3`（短连接、`asyncio.to_thread`）、WAL、`BEGIN IMMEDIATE`、`foreign_keys=ON`、
  `busy_timeout=5000`；`initialize()` 自动执行迁移；数据库版本高于支持版本抛 `SchemaVersionError`。
- **Persistence 协议 v0.5**：`commit/claim_tool_call/complete_tool_call/reclaim_tool_call/record_approval`
  均显式 `holder`，在同一事务内校验 holder + 过期时间 + 乐观版本；不匹配抛 `LeaseLostError` /
  `VersionConflict` 且不写入。`lookup_claim` 只读、用于恢复分类。
- **租约**：`SqliteConversationGuard` 实现 `ConversationGuard`，TTL 默认 300s，后台心跳按 ttl/3 续租；
  同 holder 重复获取幂等；未过期且旧进程活着拒绝；过期或旧进程死亡可接管；release 只删自己的租约。
- **claim/dedup**：新记录必须是 `CLAIMED`；重复 claim 返回既有状态/结果，不重复执行。`complete_tool_call`
  映射 success→SUCCEEDED、error/denied/timeout→FAILED、cancelled→CANCELLED、unknown_outcome→UNKNOWN_OUTCOME；
  相同结果幂等，结果不同冲突。`reclaim_tool_call` 只用于 `CLAIMED/RUNNING` 且调用方确认 `side_effect=none`。
- **Loop checkpoint**：事件先缓冲；`DefaultAgentLoop` 在 run 开始、模型调用前/响应写回后、工具调用前/结果
  消息后、进入/离开审批后、终态后调用 `commit(state, state.version, buffered_events, holder=...)`。
  `persistence=None` 时完全保持纯内存路径。
- **配置**：`[persistence] enabled = false`（默认关闭以兼容 M1–M3）、
  `path = ".runtime/state.db"`（相对 workspace）、`RAR_PERSISTENCE_ENABLED`、`RAR_PERSISTENCE_PATH`；
  `rar ask --persist` 与 `rar resume` 自动启用。启用后 `AgentService` 默认使用 SQLite guard/persistence。

**resume 分类（`application.resume.resume_conversation` / `DefaultAgentLoop.resume`）**

| 未完成工具调用的情况 | 处理 |
|---|---|
| 无 claim（从未开始） | 重新走 Policy/审批 → claim → 执行 |
| 已有 SUCCEEDED/FAILED/CANCELLED 结果 | 不执行；补写存储结果到 tool 消息 |
| CLAIMED/RUNNING 且 `side_effect=none` | `reclaim_tool_call`（attempts+1）后重试 |
| CLAIMED/RUNNING 且 `side_effect!=none` | 标 `UNKNOWN_OUTCOME`、补"结果未知/不自动重放"tool 消息、转 `WAITING_APPROVAL`、写 `tool.unknown_outcome` 事件、停止且不调用模型 |
| UNKNOWN_OUTCOME | 保持人工处理；再 resume 仍返回人工结果，不重放、不重复追加消息 |
| 终态 run | 不可 resume（`RunNotActiveError`） |

正常 resume 会接管租约、写 `run.resumed`（记录 old_holder）、加载已持久化 Approval、重新解决普通
WAITING_APPROVAL 审批；入口返回 `ResumeOutcome`，人工处理时 `manual_intervention_required=true`、
`result=None`、`unknown_outcome_call_ids=[...]`。CLI `rar resume` 此时退出码 2。

### 6.6 可观测性

- **结构化事件**：意图先于结果（`model.requested` 在调用 provider 前 commit；工具执行前 claim/propose）。
- **脱敏**：`domain.redaction` 递归处理 attributes：
  - 敏感 key（api_key/password/token/authorization 等）替换 `[REDACTED]`；
  - `sk-…`、`ghp_…`、Bearer、`key=value` 模式替换；
  - 字符串截断到默认 500 字符；嵌套 Mapping/list 递归。
  `RedactingEventSink` 包装实时 sink（`AgentService` 默认使用），SQLite 写入前再次脱敏（持久化边界防御）。
- **查看器**：`RunViewer` 只读查询 `conversation/run_state/event/tool_call/approval`，不修改数据库；
  提供 `list_runs(limit)`、`get_run(conversation_or_run)`；`render_summary` / `render_detail` 输出时间线
  （步骤、耗时、错误、审批事件、compaction manifest、终止原因、工具调用、审批）。
- **CLI**：`rar runs list [--limit N] [--json]`、`rar runs show <conversation_or_run> [--json]`。
- 已知边界：数据库文件仍含明文消息内容；脱敏是 best-effort 模式匹配，不是磁盘加密。

### 6.7 Coding Agent 最小闭环（M5）

- **apply_patch**：解析普通 unified diff（修改/新建 UTF-8 文本）；`---`/`+++`/`@@`；精确 context
  匹配；先在内存计算所有文件新内容，全部校验通过后原子写；失败回滚已写文件；拒绝删除/重命名/二进制、
  `.git`/`.runtime`/敏感路径、符号链接逃逸。
- **run_tests**：运行 `[coding] test_command`（默认 `[sys.executable, "-m", "pytest", "-q"]`）+ 可选相对
  targets；复用受限命令执行；非零退出返回 `execution_failed`，details 含 `exit_code` 与输出。
- **WorkspaceGuard**：每个 ask/resume 开始抓初始快照（排除 `.git/.runtime` 与缓存）；若为 git 仓库，
  `git status --porcelain` 中已有未提交/未跟踪路径受保护，`apply_patch` 拒绝覆盖；其他文件通过基线
  哈希检测运行中外部漂移；成功后更新基线；`unified_diff()` 生成相对初始快照的真实 diff。
- **plan/execute 模式**：`[coding] mode = "execute" | "plan"`（`RAR_CODING_MODE`），CLI `rar ask --plan`；
  plan 模式只注册只读工具（`read_file` / `search_text`），不注册 `run_command`/`apply_patch`/`run_tests`。
- **测试反馈与有限修复**：`run_tests` 失败是普通工具结果，模型看到退出码/输出后可继续 patch 修复；
  修复循环复用 `RunLimits`（max_steps/deadline/max_tool_calls）与上下文预算；耗尽时 `LIMIT_REACHED`，
  失败证据留在工具消息/事件中；不会自动无限重试。
- **CLI 完成声明**：`AgentService.last_workspace_diff()` / `last_test_results()`；`rar ask`/`rar resume`
  输出真实 diff 与最后一次 run_tests 结果摘要。
- **coding benchmark**：`examples/coding_repo/` + 三个 case：`m5_bug_fix_add`（修复 add）、
  `m5_small_feature_slugify`（新增 slugify）、`m5_refactor_summarize`（等价重构 summarize）；
  每个 case `apply_patch` → 真实 pytest `run_tests` → 答案，断言含 `tool_names`、`tool_output_contains`（passed）、
  `file_contains`、`answer_contains`；报告包含 `workspace_diff`。

### 6.8 Skills（M6）

- 位置：`<workspace>/.skills/<name>/SKILL.md`；只读 markdown 指令包，不含可执行代码。
- frontmatter 必填 `name`（小写 kebab-case，必须与目录名一致）、`description`、`version`；正文非空；
  其他字段拒绝；记录 source 与 sha256。
- `FileSkillLoader` 每次构建上下文重新读取（动态加载）；拒绝符号链接、越界目录、非 UTF-8、超大小上限、
  非法/缺字段 frontmatter；缺失 `.skills` 返回空。
- `SkillsInstructionsLoader` 只注入 `[skills] trusted` 显式列名的技能，以 `## Skill: name@version`
  追加到根 `AGENTS.md` 之后，组合后的 source 含 `skill:name@version`、sha256/size 进入上下文 manifest；
  未信任技能即使存在也不注入。核心 `AgentLoop` 不修改。
- 配置：`[skills] enabled=false`（默认关闭）、`dir=".skills"`、`trusted=[]`、`max_bytes=64000`；
  `RAR_SKILLS_ENABLED=true` 可启用。示例：`examples/skills/release-notes/SKILL.md`。

## 7. 快速开始

### 7.1 环境与门禁

```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
uv run pytest -q
```

### 7.2 离线 benchmark（无需密钥/网络）

```bash
uv run rar run --fixture benchmarks/cases/m1_repo_qa.yaml
uv run rar run --fixture benchmarks/cases/m3_long_context.yaml
uv run rar run --fixture benchmarks/cases/m5_bug_fix_add.yaml
uv run rar run --fixture benchmarks/cases/m5_small_feature_slugify.yaml
uv run rar run --fixture benchmarks/cases/m5_refactor_summarize.yaml
```

每个 case 在临时目录复制 fixture 后运行，不污染仓库；`m1` 为读代码问答（只读），`m3` 为小预算超长日志
（触发裁剪/结构化摘要并验证信息保留），`m5` 三个为真实 patch + pytest 验证（报告真实 diff）。

### 7.3 真实模型（需环境变量密钥，未在 CI 验证）

```bash
export RAR_PROVIDER_API_KEY=sk-...          # 只从环境变量读；配置文件中出现 api_key 会报错
export RAR_PROVIDER_BASE_URL=https://api.deepseek.com/v1
export RAR_PROVIDER_MODEL=deepseek-chat

uv run rar ask "配置的加载顺序是什么？" -w examples/small_repo --show-events
uv run rar ask "修复 calc.py 的 add 并运行 tests/test_add.py" -w examples/coding_repo --plan
uv run rar ask "修复 calc.py 并运行测试" -w examples/coding_repo --persist
uv run rar resume <conversation_id> -w examples/coding_repo
uv run rar runs list -w examples/coding_repo --json
uv run rar runs show <run_id_or_conversation> -w examples/coding_repo --json
```

> 真实模型端点 smoke 尚未执行（开发环境无密钥）；Provider 映射/重试由单元与契约测试覆盖，CI 用
> FakeProvider 确定性重放。`--persist` 开启 SQLite；不传时默认内存路径。交互式审批默认对中风险工具询问
> y/N；`--no-approval` 用 `DenyAllApprover`（一律拒绝）。

## 8. 配置速览

优先级：默认值 → `reliable-agent.toml` → 环境变量（如设置）；未知字段/非法值直接报错并指出字段。

```toml
[runtime]
max_steps = 12
deadline_seconds = 300
# max_tool_calls = ...

[tools]
read_roots = ["."]
max_output_bytes = 200000
default_timeout_seconds = 30
max_retries = 1
retry_backoff_seconds = 0.1
command_allowlist = []          # 空 = 内置窄只读白名单 ls/cat/head/tail/wc

[policy]
allowed_medium_tools = []       # 默认空：中风险工具一律需审批或隐藏
approval_timeout_seconds = 300

[sandbox]
required = false

[context]
max_input_tokens = 128000
reserved_output_tokens = 2048
safety_margin_tokens = 512
max_tool_output_tokens = 2000
keep_recent_messages = 6
project_instructions_max_bytes = 64000

[persistence]
enabled = false                 # 启用后用 SQLite；或 rar ask --persist
path = ".runtime/state.db"      # 相对 workspace

[coding]
mode = "execute"                # "plan" 只注册只读工具
# test_command = ["python3", "-m", "pytest", "-q"]

[skills]
enabled = false
dir = ".skills"
trusted = []                    # 只有显式列名的 skill 会注入
max_bytes = 64000
```

常用环境变量：`RAR_PROVIDER_API_KEY`（唯一密钥来源）、`RAR_PROVIDER_BASE_URL`、`RAR_PROVIDER_MODEL`、
`RAR_MAX_STEPS`、`RAR_DEADLINE_SECONDS`、`RAR_MAX_TOOL_CALLS`、`RAR_MAX_OUTPUT_BYTES`、
`RAR_APPROVAL_TIMEOUT_SECONDS`、`RAR_CONTEXT_MAX_INPUT_TOKENS`、`RAR_PERSISTENCE_ENABLED`、
`RAR_PERSISTENCE_PATH`、`RAR_CODING_MODE`、`RAR_SKILLS_ENABLED` 等。

## 9. CLI 命令

| 命令 | 作用 |
|---|---|
| `rar ask "<问题>" -w <workspace>` | 真实模型问答；`--show-events`、`--max-steps`、`--no-approval`、`--approval-timeout`、`--persist`、`--plan` |
| `rar resume <conversation_id> -w <workspace>` | 恢复 SQLite 中未结束 run；人工处理未知副作用时退出码 2；支持 `--show-events`/审批选项 |
| `rar run --fixture <case.yaml>` | 离线确定性 benchmark 重放；打印通过/失败断言、context 指标与工作区 diff |
| `rar runs list [-w] [--limit] [--json]` | 列出最近持久化 run 摘要 |
| `rar runs show <conversation_or_run> [--json]` | 只读时间线：步骤、耗时、错误、审批、compaction manifest、终止原因、工具调用 |

## 10. 工程实践与质量保证

- **文档链**：`docs/engineering-spec.md`（SSOT）→ `docs/adr/0001…0010` → `docs/plan.md` 工单/证据 →
  `docs/security.md` 威胁与限制 → `docs/release.md` 复现与发布；`ARCHITECTURE` 图由脚本生成。
- **测试分层**：`tests/unit/`、`tests/contract/`、`tests/integration/`、`tests/e2e/`、
  `tests/failure_injection/`（审批故障 + 9 条崩溃点矩阵）；默认禁用网络，`@pytest.mark.network` 才豁免。
- **测试证据**：目前 771 个测试通过；关键断言覆盖：
  - 领域纯度（AST 守卫）、状态转换、事件/终止一致性；
  - Tool Registry 策略门控/审批绑定/超时/取消/进程组清理；
  - 上下文预算/裁剪 artifact/锚点/摘要/降级/长上下文 benchmark；
  - SQLite 迁移/事务回滚/证书冲突/租约/claim/approval/脱敏/查看器；
  - resume 分类/未知副作用人工停止/审批复用；
  - Coding patch 原子性/guard/git 保护/测试失败反馈/三类任务；
  - Skills 加载/信任边界/动态注入。
- **计划与验收**：每个工单收尾记录实现摘要、关键决策、变更文件、实际执行命令与结果、未验证项；
  `docs/plan.md` 保存 M1–M6 退出条件与证据。

## 11. 目录结构（节选）

```text
docs/
  engineering-spec.md         工程规范 v0.7（SSOT）
  project-introduction.md     本文档
  architecture.md / architecture-overview.png
  plan.md                    里程碑/工单/关闭证据
  security.md                威胁模型、控制、限制
  benchmarks.md              benchmark case/断言说明
  release.md                 0.6.0 复现与发布
  adr/0001…0010              架构决策记录
src/reliable_agent/
  domain/                    纯领域类型、状态机、协议
  application/               AgentLoop、ContextEngine、Resume、RunViewer、Services
  infrastructure/            SQLite persistence、Providers、Tools、Artifacts、Skills
  interfaces/cli.py          rar CLI
  benchmarks/case.py|runner.py
  config.py
benchmarks/cases/
  m1_repo_qa.yaml
  m3_long_context.yaml
  m5_bug_fix_add.yaml
  m5_small_feature_slugify.yaml
  m5_refactor_summarize.yaml
examples/
  small_repo/                读代码问答 fixture
  coding_repo/               coding benchmark fixture
  skills/release-notes/      Skills 格式示例
tests/                       unit / contract / integration / e2e / failure_injection
```

## 12. 适用场景与如何扩展

**适合**：

- 想理解/教学 Agent Runtime 核心机制的工程师：可读、可测试、ADR 驱动的完整小型实现；
- 需要在本地可控环境中运行工具型 Agent 的团队：明确的审批、预算、恢复与审计边界；
- 想把可靠性研究（重试/幂等/崩溃恢复/上下文压缩）落到可运行代码的开发者。

**不适合直接当生产平台**：没有容器强隔离、没有真实模型 smoke、没有分布式租约/多节点部署；
数据库含明文会话；未知副作用只有人工停止标记，没有补偿流程。

**扩展点（通常不需要改核心循环）**：

- 新工具：实现 `DeclaredTool`（Pydantic 参数模型 + risk/side_effect）→ 在 `AgentService._build_registry`
  注册并明确 Policy/审批边界；修改安全边界先写 ADR。
- 新 Provider：实现 `ModelProvider`（core 只认自有类型；供应商格式只进 adapter）。
- 新上下文策略：替换 `TokenEstimator` / `Summarizer` / `ContextEngine` / `ArtifactStore`。
- 新持久化：实现 `Persistence` 协议；恢复入口复用 `resume_conversation`。
- 新技能：在 workspace `.skills/<name>/SKILL.md` 放置只读指令，并把 name 加入 `[skills] trusted`。
- 新验证：在 `benchmarks/cases/` 增加 YAML case（script + assertions）或 failure_injection 测试。

## 13. 已知限制与非范围（诚实声明）

- **真实模型 smoke 未执行**：无可用密钥；CI 用 FakeProvider 离线重放；真实端点差异仍需人工实跑。
- **流式未实现**：`ModelProvider.stream()` 显式抛 `NotImplementedError`（ADR-0003）。
- **持久化默认关闭**：需要 `[persistence] enabled=true` / `RAR_PERSISTENCE_ENABLED` / `rar ask --persist`；
  `tool_call.call_id` 为全局主键——跨 run 复用同一 call_id 会冲突，需调用方保证唯一（彻底支持需迁移为
  `(run_id, call_id)` 复合键）。
- **未知副作用**：只做停止/标记（`WAITING_APPROVAL`），没有人工解除或自动补偿命令。
- **沙箱**：只有 `Sandbox` 协议与 `UnavailableSandbox`，无容器实现；`run_command`/`run_tests` 执行仓库
  代码和测试属于同一信任边界；路径/符号链接限制是尽力而为，不是强隔离。
- **上下文**：模型总结式压缩、确定性裁剪阶段、嵌套 `AGENTS.md`、周期/显式触发压缩未实现。
- **Coding**：`apply_patch` 无删除/重命名/二进制；无自动回滚/git commit；WorkspaceGuard 的 resume 重置会
  重新取基线（未持久化初始 workspace 快照）；`run_tests` 需审批/预批准。
- **可观测性**：事件脱敏是 best-effort 模式匹配；SQLite 文件含明文消息；无外部 tracing 后端。
- **M6 范围**：按计划只做 Skills；**MCP、Subagent、FastAPI 服务未实现**（后续按需求另开 ADR）。
- **单机/单活跃 run**：会话租约基于本机 PID 判活，非分布式；同一 conversation 同时只允许一个活跃 run。
- **依赖/版本**：`.python-version` 为 3.13，`pyproject.toml` 要求 Python ≥3.12；使用 `uv`。

## 14. 里程碑证据索引

- 规范：[docs/engineering-spec.md](engineering-spec.md)（v0.7）
- 计划与验收：[docs/plan.md](plan.md)（M1–M6 全部关闭；每工单实现摘要与证据）
- 架构图：[docs/architecture-overview.png](architecture-overview.png)
- 安全限制：[docs/security.md](security.md)
- Benchmark：[docs/benchmarks.md](benchmarks.md)
- 复现与发布：[docs/release.md](release.md)
- ADR：[0001 分层](adr/0001-core-boundaries.md)、[0002 状态/持久化](adr/0002-persistence-and-resume.md)、
  [0003 Provider](adr/0003-provider-and-validation.md)、[0004 并发/租约](adr/0004-conversation-concurrency.md)、
  [0005 终止](adr/0005-run-termination.md)、[0006 审批](adr/0006-approval-protocol.md)、
  [0007 上下文](adr/0007-context-compaction.md)、[0008 持久化/可观测性](adr/0008-persistence-and-observability.md)、
  [0009 Coding](adr/0009-coding-agent-loop.md)、[0010 Skills](adr/0010-skills.md)

---

**总结**：Reliable Agent Runtime 是一个以"明确契约 + 可验证行为"为核心的 Agent 运行时教学/参考项目：
它在 771 个测试与 10 份 ADR 支撑下，完整演示了从模型—工具闭环到上下文压缩、失败恢复、coding 修改、
技能扩展与审计查看的全链路。它有意保持小而透明：不掩盖限制，不依赖隐藏 prompt，不伪装未实现的沙箱或
真实模型验证。
