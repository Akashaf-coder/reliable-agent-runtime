# Reliable Agent Runtime 工程规范

> 用途：作为产品需求、技术设计、Coding Agent 工作约定和里程碑验收的单一事实来源（SSOT）。  
> 状态：Draft v0.7（2026-12-21，M6 完成后按 ADR 与实现回写；M1–M6 全部关闭）  
> 适用对象：项目维护者、贡献者、AI Coding Agent  
> 实现语言：Python  
> 更新规则：接口、范围或关键技术决策发生变化时，先更新本文或新增 ADR，再修改实现。

## 变更记录

| 版本 | 日期 | 变更 |
|---|---|---|
| v0.7 | 2026-12-21 | M6 回写（ADR-0010）：Skills 只读 markdown 技能、版本/sha256、显式 trusted 信任边界、动态加载、发布文档 |
| v0.6 | 2026-12-21 | M5 回写（ADR-0009）：Coding 工具 `apply_patch`/`run_tests`、WorkspaceGuard/Git 保护、plan/execute、真实 diff 与测试反馈、coding benchmark |
| v0.5 | 2026-12-21 | M4 回写（ADR-0008）：SQLite schema/迁移、holder fencing 的 Persistence v0.5、checkpoint 与 claim/dedup、resume 与未知副作用、脱敏与 `rar runs` 查看器、持久化 opt-in 配置、崩溃故障注入 |
| v0.4 | 2026-12-16 | M3 回写（ADR-0007）：token 估算器与预算、artifact 存储与引用、根 `AGENTS.md` 加载、`DefaultContextEngine`、确定性结构化摘要、锚点与保守降级、长上下文 benchmark |
| v0.3 | 2026-12-15 | M2 回写：审批协议（ADR-0006）、策略固定判定顺序、工具执行治理（超时/有限重试/取消清理）、沙箱接口与显式降级、安全文档 |
| v0.2 | 2026-11-16 | 按 ADR-0001…0005 与 M1 实现回写：Protocol 归属、Persistence 事务、`unknown_outcome`、租约键与 fencing、`LIMIT_REACHED` 终态、流式延后、Pydantic 单一来源、命令工具边界 |
| v0.1 | 2026-11-11 | 初稿 |

---

## 1. 项目背景

项目维护者已完成 Hello-Agents，希望进一步从零实现一个轻量、可靠、可扩展的 Agent Runtime，以真正理解 Agent Loop、工具执行、上下文管理、状态恢复和可观测性。

本项目：

- 以 NousResearch Hermes Agent 的公开代码作为可阅读的实现参考；
- 以 Claude Code 官方公开资料中体现的可靠性、权限控制和编码闭环思想作为设计参考；
- 不声称复刻任何未公开实现；
- 不把社区逆向分析或推测当成已验证事实；
- 不依赖 LangGraph 等 Agent 核心编排框架；
- 允许使用通用基础库，并由 AI Coding Agent 协助实现、测试和审查。

参考项目只提供启发。本规范中定义的接口与行为才是本项目的契约。

## 2. 项目目标与非目标

### 2.1 目标

1. 实现可运行、可测试的模型—工具循环。
2. 将模型接入、循环控制、工具、上下文、策略、持久化和追踪解耦。
3. 对工具参数、超时、取消、权限、错误和结果大小进行显式治理。
4. 支持长任务中的上下文预算、裁剪与结构化压缩。
5. 支持 checkpoint/resume，并定义有副作用工具的恢复语义。
6. 构建“探索—修改—验证—总结”的 Coding Agent 闭环。
7. 用可复现测试和 benchmark 衡量迭代效果。
8. 形成适合学习、展示和继续扩展的开源工程。

### 2.2 非目标

- 不追求与 Hermes Agent、Claude Code 或其他产品 API/行为完全兼容。
- M1—M5 不实现通用工作流平台、可视化编排器或大规模分布式调度。
- 不在核心 Runtime 中引入 LangGraph、AutoGen、CrewAI 等 Agent 编排框架。
- 不自研大模型、推理引擎、容器运行时或数据库。
- 不承诺“完全安全”的任意代码执行；只定义分层防护和明确边界。
- 不以演示 UI、RAG、长期人格记忆或多 Agent 数量作为早期成功标准。
- 不使用未经基线验证的准确率、吞吐量或成本数字作为里程碑指标。

## 3. 工程原则

1. **先做窄而完整的闭环**：每个里程碑都必须可运行、可测试、可演示。
2. **显式状态优于隐式副作用**：循环阶段、工具调用和 checkpoint 都应有稳定标识。
3. **边界处校验**：模型输入输出、工具参数、持久化数据均在边界校验。
4. **默认最小权限**：未知或高风险操作不得静默执行。
5. **失败是协议的一部分**：错误要分类、可追踪，重试必须有条件和上限。
6. **核心层与供应商解耦**：供应商消息格式只存在于 Provider 适配层。
7. **事件可重放，副作用不可盲目重放**。
8. **测试行为，不测试实现细节**；关键状态机同时测试不变量。
9. **度量先有基线**：指标阈值由基准运行结果确定，不预先虚构。
10. **保持可读**：优先标准库和小型依赖，避免为“未来可能需要”提前抽象。

## 4. 系统边界与总体架构

```text
CLI / API
    |
Application Service
    |
AgentLoop ------------------------------+
    |                                   |
    +-- ModelProvider                   +-- Tracing
    +-- ToolRegistry --> Policy         +-- Persistence
    +-- ConversationState               |
    +-- ContextEngine ------------------+
```

### 4.1 单次运行主流程

```text
接收用户输入
  -> 加载或创建会话
  -> 生成运行/步骤标识并保存状态
  -> ContextEngine 组装模型上下文
  -> ModelProvider 产生文本或工具调用
  -> Policy 对工具调用做决策
  -> ToolRegistry 校验并执行工具
  -> 将结构化结果写入状态和事件日志
  -> 继续循环，直到完成、失败、取消、等待审批或达到限制
  -> 保存最终 checkpoint 与运行摘要
```

### 4.2 依赖方向

- `domain` 不依赖具体模型 SDK、数据库、CLI 或 Web 框架。
- `application` 依赖 `domain` 中的协议和实体。
- `infrastructure` 实现 Provider、SQLite、文件系统、进程执行等适配器。
- `interfaces` 只负责输入输出转换，不包含 Agent 决策逻辑。
- 组件通过构造函数注入；禁止通过全局单例隐式获取核心依赖。

## 5. 核心领域模型

以下名称是语义契约，具体可使用 `dataclass`、`Protocol`、`Enum` 或验证模型实现。

```python
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Literal, Mapping, Protocol, Sequence

Role = Literal["system", "user", "assistant", "tool"]

@dataclass(frozen=True)
class Message:
    id: str
    role: Role
    content: str
    created_at: str
    tool_call_id: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: Mapping[str, Any]

@dataclass(frozen=True)
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None

@dataclass(frozen=True)
class ModelResponse:
    text: str | None
    tool_calls: Sequence[ToolCall]
    finish_reason: str
    usage: Usage | None = None
    provider_metadata: Mapping[str, Any] = field(default_factory=dict)
```

规则：

- 所有持久化实体使用稳定、全局唯一的字符串 ID。
- 所有时间使用带时区的 UTC ISO 8601 字符串存储。
- 模型供应商原始响应不得泄漏进核心决策；仅可放入可选诊断元数据。
- 密钥、访问令牌和完整敏感环境变量不得进入消息、事件或 checkpoint。

## 6. 模块接口契约

接口示例表达边界，不要求逐字照搬。工单如需改变语义，必须先写 ADR。

### 6.1 ModelProvider

> 决策：M1 落地 OpenAI-compatible 适配器；校验用 Pydantic v2 单一来源；流式延后。见 ADR-0003。

职责：把统一模型请求转换成供应商调用，再返回供应商无关的响应/事件。

```python
@dataclass(frozen=True)
class ModelRequest:
    messages: Sequence[Message]
    tools: Sequence[Mapping[str, Any]]
    model: str
    temperature: float | None = None
    max_output_tokens: int | None = None
    request_id: str = ""

class ModelProvider(Protocol):
    async def complete(self, request: ModelRequest) -> ModelResponse: ...
    def stream(self, request: ModelRequest) -> AsyncIterator["ModelEvent"]: ...
```

契约：

- 统一处理认证、供应商格式转换、超时和响应解析。
- `request_id` 在重试期间保持不变；每次尝试另有 `attempt_id` 记录在 tracing 中。
- 只重试明确可重试错误，并遵守有限次数与退避策略。
- 流式事件必须能归并成与非流式响应语义等价的 `ModelResponse`。
  **M1–M2 不实现流式**：`stream()` 保留在协议中，所有实现必须显式抛 `NotImplementedError`，
  不得返回空流伪装支持（ADR-0003 §4）；真实流式契约由实现时的 ADR 定稿。
- 模型请求视为幂等：429、5xx、连接错误与超时可有限重试；参数错误、鉴权失败、审批等待不重试（ADR-0003 §6）。
- 不在 Provider 内执行工具、修改会话或决定循环终止。

### 6.2 AgentLoop

职责：驱动状态机，协调上下文、模型、工具、策略、持久化和追踪。

```python
@dataclass(frozen=True)
class RunLimits:
    max_steps: int
    deadline_seconds: float | None = None
    max_tool_calls: int | None = None

class AgentLoop(Protocol):
    async def run(
        self,
        state: "ConversationState",
        limits: RunLimits,
    ) -> "RunResult": ...
```

状态（ADR-0005）：

```text
CREATED -> RUNNING -> WAITING_APPROVAL | COMPLETED | LIMIT_REACHED | FAILED | CANCELLED
```

终止原因是可机器判定的枚举，且**唯一决定运行状态**：

| `termination` | 状态 |
|---|---|
| `final_answer` | `COMPLETED` |
| `max_steps` / `max_tool_calls` / `deadline` | `LIMIT_REACHED` |
| `cancelled` | `CANCELLED` |
| `failed` | `FAILED` |

`LIMIT_REACHED` 与 `COMPLETED` 分开，是为了不让「预算用完」污染成功率与失败率统计，
也为了让 M4 能区分「值得续做」与「需要排查」。

契约与不变量：

- 每一步在调用外部系统前写入意图事件，完成后写入结果事件。
- 达到步骤、工具次数、时间或上下文限制时，产生明确终止原因并落入 `LIMIT_REACHED`。
- 预算耗尽时，assistant 消息里未执行的工具调用必须补一条 `status=cancelled` 的合成结果，
  消息内容明确写「未执行」，不得留下悬空调用（ADR-0005 §4）。
- 同一 `conversation` 同一时刻只允许一个活跃 run；第二个请求 fail-closed 抛 `ConversationBusyError`，
  不排队、不静默降级（ADR-0004）。
- 一条 assistant 工具调用必须对应一条带相同 `tool_call_id` 的工具结果。
- 等待审批不是失败；恢复后继续原调用，不新建语义不同的调用。
- **审批是循环里的独立阶段**（ADR-0006 §1）：Policy 只返回 `require_approval`；循环负责
  `WAITING_APPROVAL` 进出、请求审批人、写 `tool.approval_requested/approved/denied` 事件，
  批准后把授权通过 `ToolContext.approvals` 交给注册表复核并执行**一次**。被拒是正常结果，
  循环继续，模型收到 `denied` 的结构化结果。
- 异常路径一律 fail-closed：没有审批人、等待超时、审批人自身抛异常都转成 `denied`
  （`reason` 分别为 `no_approver` / `approval_timeout` / `approver_error`）。
- 审批等待计入运行 deadline 但不计入 `max_steps`；等待期间响应取消。
- 取消应尽快向 Provider 和 Tool 执行器传播。
- 不包含供应商专有消息解析和具体工具实现。

### 6.3 ToolRegistry

职责：注册工具定义、输出模型可见 schema、校验参数并分发执行。

```python
class Tool(Protocol):
    name: str
    description: str
    input_schema: Mapping[str, Any]
    risk: str
    side_effect: str

    async def execute(self, arguments: Mapping[str, Any], ctx: "ToolContext") -> "ToolResult": ...

class ToolRegistry(Protocol):
    def register(self, tool: Tool) -> None: ...
    def schemas(self) -> Sequence[Mapping[str, Any]]: ...
    async def invoke(self, call: ToolCall, ctx: "ToolContext") -> "ToolResult": ...
```

契约：

- 工具名唯一；重复注册立即失败。
- 执行前使用工具 schema 校验参数，拒绝额外字段的策略由工具明确声明。
- `input_schema` 由参数模型导出（M1 用 Pydantic v2），schema 与校验共用同一来源；
  M1 约定参数不嵌套（无 `$defs`/`$ref`），且必须 `additionalProperties: false`（ADR-0003 §2）。
- 未知工具不执行，返回结构化 `tool_not_found`。
- Registry 不绕过 Policy；对外只暴露经策略门控的调用入口。
- 工具描述必须说明适用范围、参数、输出和副作用，不能依赖隐藏 prompt 修复歧义。

### 6.4 ConversationState

职责：保存会话、运行和消息的权威内存视图；维护状态不变量。

```python
@dataclass
class ConversationState:
    conversation_id: str
    run_id: str
    status: RunStatus          # 枚举，不是裸 str
    messages: list[Message]
    step: int = 0
    pending_approval: str | None = None
    summary: str | None = None
    facts: dict[str, Any] = field(default_factory=dict)
    version: int = 0
```

契约：

- 只能通过命名方法改变关键状态，例如 `append_message`、`begin_step`、`complete`。
  `status` 是 `RunStatus` 枚举（含 `LIMIT_REACHED`），非法转换抛领域错误。
- 状态转换需校验；终态不能重新进入 `RUNNING`，恢复操作需创建新 run 或显式 resume 事件。
- `RUNNING -> RUNNING` 是合法的自反转换，专用于崩溃后的原地 resume（ADR-0002 §5）。
- `WAITING_APPROVAL` 不能直接完成，必须先解决审批回到 `RUNNING`；它只能被失败或取消直接终止。
- 一条会话同一时刻只有一个活跃 run（ADR-0004）；并发需求通过新会话或后续的 fork 表达。
- `version` 用于乐观并发控制；保存旧版本应冲突而非覆盖。
- `facts` 只存可序列化、结构化、重建运行所需的数据。

### 6.5 ContextEngine

职责：在模型限制和项目策略内选择、裁剪、压缩并组装上下文。

```python
@dataclass(frozen=True)
class ContextBudget:
    max_input_tokens: int
    reserved_output_tokens: int
    safety_margin_tokens: int

@dataclass(frozen=True)
class PreparedContext:
    messages: Sequence[Message]
    estimated_tokens: int
    compaction_applied: bool
    manifest: Mapping[str, Any]

class ContextEngine(Protocol):
    async def prepare(
        self,
        state: ConversationState,
        budget: ContextBudget,
    ) -> PreparedContext: ...
```

契约：

- 预算计算保留输出空间和安全余量。
- system/project 指令、当前用户目标、未完成工具调用及其结果不得被孤立删除。
- 所有压缩都生成 manifest，记录策略、输入范围、保留项和摘要版本。
- token 估算器可替换；无法获得精确计数时明确标记为估算。
- 压缩失败不得静默丢失消息，应返回显式错误或使用已配置的保守降级策略。

M3 实现（ADR-0007）：

- `ContextBudget.available_input_tokens = max_input_tokens - reserved_output_tokens - safety_margin_tokens`，
  必须为正；`PreparedContext.messages` 归一为 tuple，`manifest` 浅冻结。
- `DefaultContextEngine.prepare()` 是**纯函数**：不改 `state.messages`、不写事件；压缩时由循环写
  `context.compacted`，attributes 只含 manifest（不含原文）。
- manifest 必含 `estimator`/`is_estimate`、`strategy`（`none` / `trim_tool_outputs` / `structured_summary` /
  `conservative_fallback`）、预算与 `before_tokens`/`after_tokens`、`pruned`、`summary`（版本、摘要的
  消息 id、保留的消息 id、数量）、`omitted_message_ids`、`degraded` 与 `degradation_reason`。
- 工具 schema、runtime/项目指令、`run_state` 消息与会话消息全部计入输入估算；估算器可替换，
  默认 `heuristic-v1`。

### 6.6 Policy

职责：根据工具、参数、执行环境和用户授权作出允许、拒绝或待审批决策。

```python
PolicyDecision = Literal["allow", "deny", "require_approval"]

@dataclass(frozen=True)
class PolicyResult:
    decision: PolicyDecision
    reason_code: str
    user_message: str
    constraints: Mapping[str, Any] = field(default_factory=dict)

class Policy(Protocol):
    async def evaluate(self, call: ToolCall, ctx: "PolicyContext") -> PolicyResult: ...
```

契约：

- 默认拒绝未知工具、越界路径和未分类副作用。
- Policy 结果与调用参数摘要写入审计事件。
- Policy 只决策，不自行执行工具。
- 用户批准须绑定 `run_id + tool_call_id + 参数摘要 + 作用域`，参数改变后批准失效。
- 环境强制限制优先于用户批准；批准不能突破容器、文件系统或平台边界。

M2 的固定判定顺序（ADR-0006 §6，不允许调换）：

```text
1. HIGH / CRITICAL       → deny（任何授权都不覆盖）
2. external_write        → deny（任何授权都不覆盖）
3. MEDIUM 或 local_write
    3a. 有匹配授权        → allow   （APPROVAL_GRANTED）
    3b. 在配置预批准清单   → allow   （CONFIGURED_MEDIUM_ALLOWED）
    3c. 其余             → require_approval
4. LOW 且无副作用         → allow
```

- 硬拒绝排在任何授权检查之前：用户点了「同意」也越不过第 1、2 条。
- 授权只对一次调用有效（`scope="once"`）；`has_grant_for` 同时校验 `run_id`、
  `tool_call_id` 与 `args_digest`。
- `allowed_medium_tools` 是操作者级**预批准**（对工具持续有效），与逐次人工授权是两回事。

### 6.7 Persistence（实现 v0.5）

职责：原子保存会话快照、事件、工具调用记录和审批记录（ADR-0008）。

```python
class Persistence(Protocol):
    async def load(self, conversation_id: str) -> ConversationState | None: ...
    async def commit(
        self,
        state: ConversationState,
        expected_version: int,
        events: Sequence["RuntimeEvent"],
        *,
        holder: str,
    ) -> int: ...
    async def append_events(self, events: Sequence["RuntimeEvent"]) -> None: ...
    async def lookup_claim(self, call_id: str) -> "ClaimResult | None": ...
    async def claim_tool_call(self, record: "ToolCallRecord", *, holder: str) -> "ClaimResult": ...
    async def complete_tool_call(self, call_id: str, result: "ToolResult", *, holder: str) -> None: ...
    async def reclaim_tool_call(self, call_id: str, *, holder: str) -> "ToolCallRecord": ...
    async def record_approval(self, approval: "Approval", *, holder: str) -> None: ...
    async def list_approvals(self, run_id: str) -> Sequence["Approval"]: ...
    async def acquire_lease(self, conversation_id: str, holder: str, *, ttl_seconds: float = 300.0) -> None: ...
    async def renew_lease(self, conversation_id: str, holder: str, *, ttl_seconds: float = 300.0) -> None: ...
    async def release_lease(self, conversation_id: str, holder: str) -> None: ...
    async def lease_holder(self, conversation_id: str) -> str | None: ...
```

契约：

- M4 实现为 SQLite（标准库 `sqlite3`；短连接、WAL、`BEGIN IMMEDIATE`、`foreign_keys=ON`、
  `busy_timeout=5000`）；schema v1 在 `schema_migrations` 中按版本向前迁移；遇到更高版本
  抛 `SchemaVersionError` 拒绝加载。
- 事件追加和关键状态更新必须在**同一个** `commit()` 事务内完成；`commit` 返回新版本号，
  调用方写回 `state.version`；事件与状态不可分别写。
- `commit` / `claim_tool_call` / `complete_tool_call` / `reclaim_tool_call` / `record_approval`
  都在同一事务内校验 holder 与过期时间（fencing），不匹配抛 `LeaseLostError` 且不写入。
- 乐观版本不匹配抛 `VersionConflict`（含 expected/actual）；`complete_tool_call` 的相同结果
  幂等、结果不同抛 `PersistentStateError`；`claim_tool_call` 既有记录 run/tool/args_digest
  不一致也拒绝（防结果替换）。
- `ClaimResult.outcome`：`CLAIMED` / `ALREADY_CLAIMED` / `ALREADY_SUCCEEDED` /
  `ALREADY_FAILED` / `UNKNOWN_OUTCOME`；只有 `CLAIMED` 允许执行。`lookup_claim` 只读，
  不创建记录。`reclaim_tool_call` 只允许 `CLAIMED`/`RUNNING`（attempts += 1），调用方必须先
  确认 `side_effect == none`。
- 租约 TTL 默认 300s，由 `SqliteConversationGuard` 后台心跳续租；过期或持有进程已死可接管。
  租约键是 `conversation_id`（ADR-0004）。
- 审批记录只存已批准 grant（approval 表）；`list_approvals(run_id)` 供 resume 恢复授权。
- 配置：`[persistence] enabled`（默认 `false`，保持 M1–M3 内存路径）、`path`（默认
  `.runtime/state.db`，相对 workspace）、`RAR_PERSISTENCE_ENABLED` / `RAR_PERSISTENCE_PATH`。
  启用后在 `AgentService.ask` 前执行迁移；CLI `rar ask --persist` 与 `rar resume` 启用。
- 时间/租约判活可注入（`now`、`pid_alive`），测试不依赖真实时钟/进程。
- **已知限制**：`tool_call.call_id` 为全局主键；启用持久化时需保证不同 run 的 call_id 不冲突
  （OpenAI 工具调用 ID 通常唯一，但任意自制/脚本 Provider 未必）；彻底支持需迁移为
  `(run_id, call_id)` 复合键。

### 6.8 Tracing

职责：记录运行、步骤、模型调用、工具调用、压缩和审批的结构化事件。

```python
class Tracer(Protocol):
    def emit(self, event: "RuntimeEvent") -> None: ...
    def span(self, name: str, attributes: Mapping[str, Any]) -> "SpanContext": ...
```

最低事件字段：

- `event_id`、`event_type`、`timestamp`；
- `conversation_id`、`run_id`、`step_id`（适用时）；
- `tool_call_id` 或 `model_request_id`（适用时）；
- `status`、`duration_ms`、`error_code`（适用时）；
- token/费用字段仅在供应商真实提供或有明确估算来源时记录。

契约：

- tracing 不得改变业务结果；追踪后端失败时按配置降级。
- 默认脱敏密钥、授权头、敏感环境变量和超长工具输出。
- 不把 prompt/文件内容完整记录作为默认行为；详细记录必须显式开启。

M4 实现（ADR-0008 §6）：`domain.redaction.redact_event()` 递归脱敏 attributes——敏感 key
（api_key/password/token/authorization 等）与 `sk-`、`ghp_`、`Bearer ...`、`key=value` 模式替换为
`[REDACTED]`，字符串截断到默认 500 字符；`RedactingEventSink` 包装实时 sink（`AgentService`
默认使用），SQLite 写入 event 表前再次脱敏。`application.run_viewer.RunViewer` 只读查询，
CLI 提供 `rar runs list` / `rar runs show <conversation_or_run>`（`--json`），展示步骤、耗时、
错误、审批事件、compaction manifest 与终止原因。数据库文件仍是明文（需文件权限/备份保护）。

## 7. 工具调用协议

### 7.1 工具定义

```json
{
  "name": "read_file",
  "description": "读取工作区内的 UTF-8 文本文件，可指定行范围。",
  "input_schema": {
    "type": "object",
    "properties": {
      "path": {"type": "string"},
      "start_line": {"type": "integer", "minimum": 1},
      "end_line": {"type": "integer", "minimum": 1}
    },
    "required": ["path"],
    "additionalProperties": false
  },
  "risk": "low",
  "side_effect": "none"
}
```

### 7.2 工具结果

```python
@dataclass(frozen=True)
class ToolResult:
    call_id: str
    status: Literal[
        "success", "error", "denied", "cancelled", "timeout", "unknown_outcome"
    ]
    output: Any | None = None
    error: "ToolError | None" = None
    truncated: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class ToolError:
    code: str
    message: str
    retryable: bool
    details: Mapping[str, Any] = field(default_factory=dict)
```

工具结果必须可序列化。给模型的错误信息应足够采取下一步，但不得包含调用栈、密钥或无界输出；完整诊断可在脱敏日志中保存。

不变量：

- `success` 当且仅当 `error is None`；`error`/`denied`/`cancelled`/`timeout` 必须携带 `ToolError`。
- `unknown_outcome` 表示「调用已发出但结果不可知」，**只能由恢复流程写入**，工具实现不得返回；
  带此状态的记录在恢复时强制转人工，禁止自动重放（ADR-0002 §2）。
- `error.details` 会被渲染进工具消息供模型自我修正，因此必须是**有界**结构化数据。

### 7.3 标准错误分类

| 错误码 | 含义 | 默认可重试 |
|---|---|---:|
| `invalid_arguments` | schema 或语义校验失败 | 否 |
| `tool_not_found` | 未注册工具 | 否 |
| `permission_denied` | 策略拒绝 | 否 |
| `approval_required` | 等待用户批准 | 否 |
| `path_out_of_scope` | 路径越界 | 否 |
| `timeout` | 超过执行时间 | 默认否，工具可显式放开 |
| `cancelled` | 用户或运行取消 | 否 |
| `rate_limited` | 外部服务限流 | 是，有限重试 |
| `transient_failure` | 暂时性依赖失败 | 是，有限重试 |
| `execution_failed` | 工具业务/进程失败 | 默认否 |
| `output_too_large` | 输出超过限制 | 否，可改用分页 |
| `internal_error` | 未分类内部错误 | 默认否 |

### 7.4 重试规则

- 只有 `retryable=true` 且操作具备幂等性或提供幂等键时才自动重试。
- 每类调用配置最大次数、退避和总时间预算；禁止无限重试。
- 参数校验、权限拒绝、审批等待和确定性执行失败不得自动重试。
- 每次尝试单独追踪，但共享逻辑调用 ID。

M2 的工具侧实现（`DeclaredTool` 基类，`[tools]` 配置）：

- 只有 `side_effect=none` 的工具才会被自动重试；有副作用的调用绝不重试
  （M2 还没有幂等键机制）。
- 只有 `error.retryable=true` 的结果才重试；超时（`status=timeout`）默认不可重试。
- `max_retries` 默认 1、上限 5；指数退避 `retry_backoff_seconds × 2^(n-1)`；
  每次重试前检查取消令牌。
- 基类统一施加超时：取 `default_timeout_seconds` 与运行剩余 deadline 的较小值；
  外层 `task.cancel` 继续以 `CancelledError` 传播，不被当作超时。
- 结果 `metadata.attempts` 记录实际尝试次数（仅重试时出现）。

## 8. 权限与安全

### 8.1 风险分层

| 等级 | 示例 | 默认策略 |
|---|---|---|
| Low | 工作区内只读、受限搜索 | 可自动允许 |
| Medium | 工作区内创建/修改文件、运行测试 | 按项目配置允许或审批 |
| High | 删除、覆盖大量文件、安装依赖、网络写操作 | 必须审批 |
| Critical | 凭据操作、系统级修改、越界写入、不可逆外部操作 | 默认拒绝 |

风险由“工具类型 + 实际参数 + 当前作用域”共同决定，不能只看工具名。

Medium 的两种处置在 M2 都已落地：

```toml
[policy]
allowed_medium_tools = ["run_command"]        # 预批准（持续有效）；默认空集
approval_timeout_seconds = 300                 # 单次审批等待上限，超时按拒绝
[tools]
command_allowlist = ["ls", "cat", "wc"]
```

- **逐次审批**（默认）：有审批人（CLI 默认交互式）时，中风险工具会被注册，调用时逐次确认；
  没有审批人时一律 fail-closed，且中风险工具不注册。
- **预批准**（`allowed_medium_tools`）：被显式列出的中风险工具无需逐次确认；
  它不能覆盖 HIGH/CRITICAL/external_write 的硬拒绝。
- 两者的区别是决策粒度：预批准对工具持续有效，人工授权只对一次调用且绑定参数摘要
  （ADR-0006 §3）。

### 8.2 文件系统

- 将工作区根目录解析为真实路径，防止 `..`、符号链接和路径前缀绕过。
- 只读和可写根目录分别配置。
- 禁止读取密钥文件的规则可配置，默认覆盖常见凭据位置和环境文件。
- 修改文件优先使用可审查 patch；大规模覆盖和删除需额外审批。

### 8.3 Shell/进程

- 使用参数数组启动可直接执行的程序；确需 shell 语义时显式标记。
- 设置工作目录、超时、输出上限和允许的环境变量。
- 子进程取消时处理整个进程组，避免遗留进程。
- 命令文本不是充分的安全边界；M2 引入容器/沙箱作为附加隔离层。
- 不向模型或日志暴露完整环境变量。

M1 的落地形态（`run_command`，Medium + local_write）：

- 只接受参数数组，代码中不存在 `shell=True` 路径；`;`、`|`、`$()` 都只是普通字符。
- 命令白名单默认 `ls`/`cat`/`head`/`tail`/`wc`；解释器（`python3`、`pytest`）默认不在名单内。
- 参数守卫拒绝绝对路径、`..` 段与 NUL 字符。**这是尽力而为**：工作区内指向外部的符号链接
  仍可能被读到，需要在文档里明说，而不是假装已隔离。
- 超时用 `killpg` 杀整个进程组（`start_new_session=True`），避免孙进程遗留。
- 子进程只继承白名单环境变量（`PATH`、`HOME`、`LANG`、`LC_ALL`、`TERM`、`TMPDIR`）。
- 非零退出码映射为 `execution_failed`，并把有界输出放进 `error.details` 供模型自我修正。
- 任何提前退出（基类超时、`task.cancel`）都清理整个进程组，不只是自身超时分支。
- 沙箱：`Sandbox` 协议 + `probe()`；`[sandbox] required = true` 且不可用时装配阶段显式失败，
  不伪装已隔离。M2 只提供接口与探测，容器适配器是可选 extra。

### 8.4 网络与秘密

- M1 默认不提供通用网络工具；后续采用域名/方法/目的白名单。
- 秘密只通过运行时配置注入，不写入仓库、checkpoint 或模型上下文。
- 外部写操作需展示目标、动作和影响范围，并使用幂等键（若服务支持）。

### 8.5 Prompt Injection 边界

来自仓库文件、网页、工具输出的文本均是不可信数据，不得自动提升为系统指令。Policy 基于程序化规则和用户授权决策，不能仅依赖模型承诺“安全”。

## 9. Context Engineering 与 Compaction

### 9.1 上下文分层

建议按稳定性和优先级组装：

1. Runtime 安全与行为指令；
2. 项目指令（例如 `AGENTS.md`）；
3. 当前任务目标、约束和验收标准；
4. 结构化运行状态与已有决策；
5. 最近对话和工具交互；
6. 按需检索的文件片段或历史摘要。

项目指令只从受信路径加载，并记录来源；嵌套指令的优先级规则必须有测试。

### 9.2 预算公式

```text
可用输入预算 = 模型上下文上限 - 预留输出 - 安全余量
```

工具 schema、系统指令和消息均计入输入。若供应商不提供可靠 tokenizer，应使用保守估算并在 manifest 标记估算器版本。

### 9.3 压缩触发

- 预计输入超过可用预算；
- 工具输出超过单条或累计限制；
- 运行达到配置的周期性 checkpoint；
- 用户显式要求压缩/总结。

### 9.4 分阶段策略

1. **Tool output pruning**：保留状态、路径、关键错误和首尾片段，将大输出保存为 artifact 引用。
2. **确定性裁剪**：清除可重新获取、已被替代的低价值内容。
3. **结构化摘要**：生成并验证以下字段：
   - 当前目标与验收标准；
   - 已完成工作；
   - 文件修改与关键符号；
   - 重要决策及理由；
   - 未解决问题、失败尝试；
   - 下一步；
   - 必须保留的工具调用/审批状态。
4. **保守降级**：摘要不可用时保留最近窗口和关键锚点，明确报告预算问题。

### 9.5 压缩不变量

- 当前用户请求、未完成调用、审批、最新错误不能丢失。
- 已声称完成的文件修改必须能由事件或仓库状态验证。
- 摘要不得把推测改写为事实；不确定信息带来源或置信标记。
- 原始事件/Artifact 可在保留策略允许时追溯，摘要不替代审计日志。
- compaction 后运行应可继续，并通过“压缩前后任务状态一致性”测试。

### 9.6 M3 实现要点（ADR-0007）

- **估算器**：`heuristic-v1` = `ceil(ascii 字符/4 + 非 ascii 字符/1.5)`，每条消息另加 4 token 固定开销；
  manifest 标记 `is_estimate=true`。
- **项目指令**：只从 workspace 根的受信路径加载 `AGENTS.md`；记录 `source`/`sha256`/`size_bytes`；
  缺失返回 None；越界符号链接、目录、超过大小上限、非 UTF-8 显式报错（不静默截断）。
  **嵌套 `AGENTS.md` 不在 M3 范围**。
- **Artifact**：内容寻址，引用 `artifact:<sha256>`（64 位小写十六进制，引用本身不是路径）；
  文件实现写在 `<workspace>/.runtime/artifacts/`，原子写入；缺失内容抛 `ArtifactNotFoundError`。
- **裁剪**：单条工具消息估算超过 `max_tool_output_tokens` 即裁剪；整体超预算时按估算从大到小裁剪
  剩余工具消息；裁剪后的消息保首尾片段 + artifact 引用 + metadata `pruned`/`artifact_ref`。
- **锚点**（不可丢弃）：leading system 指令、最后一条 user 消息、未完成的 assistant 工具调用及其后续、
  最近一条工具错误所在组、最近窗口 `keep_recent_messages`（按整组选，不拆工具调用对）；
  `facts` 与 `pending_approval` 经 `run_state` system 消息注入。
- **摘要**：`Summarizer` 协议可替换；M3 默认 `DeterministicSummarizer`（`structured-v1`），只从消息、
  `state.facts`、工具调用参数与错误结果提取，不编造；摘要以 `role=system` 合成消息插入
  （metadata `kind=compaction_summary`、`summary_version`）。
- **保守降级**：摘要异常/类型不对 → `degraded=true` 与 `degradation_reason`，保留锚点与尽可能新的
  完整消息；摘要有效但仍超预算同样降级（`still_over_budget_after_summary`）；被省略的消息 id 写入
  `omitted_message_ids`；连锚点都放不下时抛 `ContextBudgetExceeded`（显式失败）。
- **不在 M3**：模型总结式压缩、确定性裁剪阶段（§9.4 第 2 阶段）、嵌套 `AGENTS.md`、
  周期性与用户显式触发的压缩。

## 10. Checkpoint 与 Resume（M4 实现）

### 10.1 保存时机

`DefaultAgentLoop` 在注入 `persistence` 时把事件先放入缓冲，在下列点调用
`commit(state, state.version, buffered_events, holder=...)`（成功写回新版本并清空缓冲）：

- 进入 RUNNING 并写 `run.started` 后；
- 每次模型调用前（`model.requested` 已写入缓冲）、模型响应写回 assistant 消息后；
- 每次工具调用前（`tool.proposed`）与结果写回 tool 消息后；
- 进入 WAITING_APPROVAL、审批决定（approved/denied）后；
- 终态（COMPLETED/LIMIT_REACHED/FAILED/CANCELLED，包含 ProviderError 与取消）后。

工具执行在 `tool.proposed` checkpoint 之后：用 `ToolRegistry.preflight(call, ctx)` 只读判定策略
（ALLOW → claim → invoke；REQUIRE_APPROVAL → 审批通过 → record_approval → claim → invoke；
DENY/未知工具 → 不创建 claim）。claim 是单独事务（`claim_tool_call`），执行后
`complete_tool_call`，之后 tool 消息与 `tool.completed` 一起 checkpoint。`LeaseLostError`
向上传播、不转成 FAILED；内存中未提交状态不是权威状态。

### 10.2 工具调用状态机

```text
PROPOSED -> APPROVAL_PENDING -> APPROVED -> CLAIMED -> RUNNING
                                            |          |
                                            |          +-> SUCCEEDED
                                            |          +-> FAILED
                                            |          +-> CANCELLED
                                            |          +-> UNKNOWN_OUTCOME  # 只能由恢复流程写入
                                            +-> ALREADY_CLAIMED
```

`complete_tool_call` 映射：`success→SUCCEEDED`、`error/denied/timeout→FAILED`、
`cancelled→CANCELLED`、`unknown_outcome→UNKNOWN_OUTCOME`；结果写入 `result_json`。
只读、确定性工具可在崩溃后 `reclaim_tool_call` 重试（attempts += 1）；有副作用调用不得自动重试。

### 10.3 恢复算法（`application.resume.resume_conversation`）

1. `load(conversation_id)`：不存在报错；终态（COMPLETED/LIMIT_REACHED/FAILED/CANCELLED）
   不可 resume；CREATED 走 `run()` 正常开始。
2. `DefaultAgentLoop.resume()` 获取租约（活跃租约持有进程存活时 `ConversationBusyError`），
   写 `run.resumed` 事件（attributes 含 old_holder），从当前 step/messages 继续。
3. 加载 `list_approvals(run_id)`；WAITING_APPROVAL 的普通未决审批重新进入审批流程；
   已持久化的批准 grant 直接复用。
4. 找出未完成的 assistant tool_calls（有 tool_calls 但无对应 tool 消息），按 `lookup_claim` 分类：

   | 情况 | 处理 |
   |---|---|
   | 无 claim | 正常重新走 Policy/审批 → claim → 执行 |
   | `SUCCEEDED`/`FAILED`/`CANCELLED` 且有存储结果 | 不执行；补写 tool 消息 |
   | `CLAIMED`/`RUNNING` 且 `side_effect=none` | `reclaim_tool_call`（attempts+1）后重试（preclaimed 路径） |
   | `CLAIMED`/`RUNNING` 且 `side_effect!=none` | 标记 `UNKNOWN_OUTCOME`、补"结果未知/不自动重放"tool 消息、`state.wait_for_approval(call_id)`、写 `tool.unknown_outcome`、停止且不调用模型 |
   | `UNKNOWN_OUTCOME` | 保持人工处理、不重放；再次 resume 仍返回人工结果 |

5. 全部未决调用解决后（或正常审批解决后）继续 `_run_until_terminal`。
6. `resume_conversation` 返回 `ResumeOutcome`：正常带 `result`；人工处理时
   `manual_intervention_required=true`、`result=None`、`unknown_outcome_call_ids` 列表。
   CLI `rar resume` 在人工处理时退出码 2。

不得以"最后一条消息看起来未完成"为依据盲目重放工具；M4 不提供未知副作用的人工解除/补偿命令
（后续里程碑提供）。

## 11. 技术栈

### 11.1 基线

- Python 3.12+；
- `asyncio`：异步 I/O 与取消传播；
- `typing.Protocol`、`dataclasses`：核心接口与实体；
- Pydantic v2：外部边界与工具参数校验（**已选定**，见 ADR-0003 §2；M6 引入纯 JSON Schema 工具时再补兜底路径）；
- HTTPX：模型/外部 HTTP 适配（不引入供应商 SDK）；
- SQLite：M4 默认持久化；
- Typer：CLI（M1 已使用）；
- pytest、pytest-asyncio：测试；
- Ruff：lint/format；
- mypy（**已选定**，`strict = true`）：静态类型检查；
- `uv`：依赖和虚拟环境管理（若团队环境不适用，可用标准替代并记录）。

### 11.2 依赖政策

- 锁定直接与传递依赖，提交 lockfile。
- 新增运行时依赖需在 PR/工单说明：用途、替代方案、许可证和维护风险。
- 核心层不依赖供应商 SDK 类型；SDK 只存在于适配器。
- 沙箱、遥测和 Web API 属于可选 extra，避免基础安装过重。

## 12. 建议目录树

```text
reliable-agent-runtime/
├── pyproject.toml
├── uv.lock
├── README.md
├── CHANGELOG.md
├── AGENTS.md
├── .env.example
├── docs/
│   ├── engineering-spec.md
│   ├── architecture.md
│   ├── benchmarks.md
│   ├── plan.md
│   ├── security.md          # 威胁模型与控制（M2 交付）
│   └── adr/
│       ├── 0000-template.md
│       ├── 0001-core-boundaries.md
│       ├── 0002-persistence-and-resume.md
│       ├── 0003-provider-and-validation.md
│       ├── 0004-conversation-concurrency.md
│       ├── 0005-run-termination.md
│       ├── 0006-approval-protocol.md
│       ├── 0007-context-compaction.md
│       ├── 0008-persistence-and-observability.md
│       ├── 0009-coding-agent-loop.md
│       └── 0010-skills.md
├── src/reliable_agent/
│   ├── domain/              # 实体、状态机、错误、事件、Protocol（仅标准库）
│   │   ├── context.py
│   │   ├── context_engine.py
│   │   ├── digest.py
│   │   ├── errors.py
│   │   ├── events.py
│   │   ├── ids.py
│   │   ├── messages.py
│   │   ├── persistence.py
│   │   ├── policy.py
│   │   ├── protocols.py
│   │   ├── redaction.py
│   │   ├── risk.py
│   │   ├── skills.py
│   │   ├── state.py
│   │   └── tools.py
│   ├── application/
│   │   ├── agent_loop.py
│   │   ├── conversation_guard.py
│   │   ├── event_sinks.py
│   │   ├── policy.py
│   │   ├── resume.py
│   │   ├── run_viewer.py
│   │   ├── services.py
│   │   ├── summarizer.py
│   │   ├── token_estimator.py
│   │   ├── tool_registry.py
│   │   ├── approvers.py
│   │   └── context_engine.py
│   ├── infrastructure/
│   │   ├── providers/
│   │   │   ├── fake.py
│   │   │   └── openai_compat.py
│   │   ├── tools/
│   │   │   ├── base.py
│   │   │   ├── paths.py
│   │   │   ├── fs.py
│   │   │   ├── search.py
│   │   │   └── command.py
│   │   ├── artifacts/             # 内容寻址 artifact 存储（M3）
│   │   ├── instructions.py         # 根 AGENTS.md 加载（M3）
│   │   ├── skills.py               # Skills 加载（M6）
│   │   ├── persistence/           # schema/database/sqlite/guard（M4）
│   │   └── sandbox/               # 协议与 UnavailableSandbox（M2）；容器适配器为可选 extra
│   ├── benchmarks/
│   │   ├── case.py
│   │   └── runner.py
│   ├── interfaces/
│   │   └── cli.py
│   └── config.py
├── tests/
│   ├── unit/
│   ├── contract/
│   ├── integration/
│   ├── e2e/
│   ├── fixtures/
│   └── failure_injection/         # 审批故障注入（M2）+ 崩溃注入（M4）
├── benchmarks/
│   ├── cases/
│   └── baselines/                 # 首次基线后
├── examples/
│   ├── small_repo/
│   └── coding_repo/
└── scripts/
```

> v0.2 说明：benchmark 的**逻辑**放在 `src/reliable_agent/benchmarks/`（CLI 需要 import 它），
> 仓库根的 `benchmarks/` 只放 case 与基线数据。这是对原目录树的修正。

M1 只创建当前需要的目录，避免一次性生成空模块。

## 13. M1—M6 迭代计划

时间是建议顺序，不是承诺。每个里程碑在前一阶段验收通过后开始。

### M1：最小可运行 Runtime

范围：

- 统一消息、模型响应、工具调用和错误模型；
- 一个 ModelProvider 适配器和可控 FakeProvider；
- 非流式 AgentLoop，随后增加基础流式事件；
- ToolRegistry；
- `read_file`、`search_text` 和受限 `run_command`；
- 内存 ConversationState；
- CLI；
- 单元测试和一个端到端演示。

验收：

- Agent 能在示例仓库中读取、搜索并回答代码问题。
- FakeProvider 可确定性驱动“模型—工具—模型—完成”闭环。
- 未知工具、错误参数、工具失败、步骤上限和取消均有结构化结果；预算耗尽落 `LIMIT_REACHED`（ADR-0005）。
- 一条 `rar run --fixture <case>` 命令能确定性重放 benchmark case 并给出证据。
- Provider 与 Tool 可替换，核心测试不访问真实网络。
- README 能让新环境完成安装和演示；CI 执行 lint、type check 和 tests。

非范围：SQLite、完整权限审批、自动修改代码、复杂 compaction。

### M2：可靠工具执行

范围：

- JSON Schema/语义校验；
- 统一错误分类、超时、取消和有限重试；
- Policy 与审批状态；
- 文件系统作用域控制；
- 命令执行资源限制；
- 可选容器沙箱适配器；
- 安全测试和故障注入。

验收：

- 高风险样例在无批准时不执行，批准与精确调用绑定。
- 路径遍历、符号链接越界、超时、超大输出和遗留进程有自动化测试。
- 非幂等操作不会因瞬时错误被盲目重试。
- Sandbox 不可用时明确失败或按配置降级，不伪装为已隔离。

### M3：Context Engineering

范围：

- token/字符预算抽象；
- 工具输出分页、artifact 化与裁剪；
- project instructions 加载；
- truncation、summary、structured compaction；
- compaction manifest 与相关 benchmark。

验收：

- 人工构造的超长会话可在预算内继续执行。
- 压缩后保留当前目标、关键决策、文件变化、未完成调用和下一步。
- 压缩策略可替换，失败有保守降级和可观测事件。
- benchmark 同时报告上下文规模、任务结果和信息保留情况，不只报告 token 减少。

### M4：状态恢复与可观测性

范围：

- SQLite schema 与迁移；
- checkpoint、事件日志、乐观并发控制；
- tool claim/deduplication；
- resume；
- 结构化 tracing、脱敏和运行查看命令；
- 崩溃点故障注入。

验收：

- 在定义的模型前后、工具前后和 compaction 后崩溃均能恢复到一致状态。
- 已成功记录的副作用调用恢复后不重复执行。
- 结果未知的调用转入人工处理，不自动重放。
- 可以仅凭 run ID 查看步骤、耗时、错误、审批和压缩记录。

### M5：Coding Agent 闭环

范围：

- 仓库探索与项目指令；
- patch 工具、diff 展示和文件修改策略；
- plan/execute 模式；
- 测试选择、执行、失败反馈与有限修复循环；
- Git 状态保护；
- 小型 coding benchmark。

验收：

- 在隔离 fixture 仓库完成至少三类任务：修复缺陷、小功能、重构且保持行为。
- 每次完成声明都附真实 diff 和测试结果；未运行测试时明确说明。
- 不覆盖用户已有改动，不修改任务范围外文件。
- 修复循环受步骤/时间限制，重复失败后给出证据并停止。

### M5 实现回写（v0.6，ADR-0009）

- 新工具：`apply_patch(patch)`（unified diff；修改/新建普通文本；精确 context；全量校验后原子写，
  失败回滚；拒绝删除/重命名/二进制；路径/敏感/符号链接边界）与 `run_tests(targets, timeout_seconds)`（配置
  `test_command` + 相对 targets；复用 RunCommandTool；失败返回 exit_code 与输出）。两者 `MEDIUM`/`LOCAL_WRITE`，
  默认需审批，benchmark 用例可 `allowed_medium_tools` 预批准。
- `WorkspaceGuard`：每个 `ask`/`resume` 重置初始快照；git 未提交/未跟踪路径与运行中漂移拒绝写入；
  `unified_diff()` 给出真实 diff；`AgentService.last_workspace_diff()` / `last_test_results()` 供 CLI 输出。
- 配置 `[coding] mode = "execute" | "plan"`、`test_command = [python, -m, pytest, -q]`（`RAR_CODING_MODE`）；
  plan 模式仅注册只读工具；CLI `rar ask --plan`。
- 修复循环复用 `RunLimits`（`max_steps`/`deadline_seconds`/`max_tool_calls`）与上下文预算；失败测试输出
  作为普通工具结果进入下一步，预算耗尽落 `LIMIT_REACHED`；不新增终止原因或自动无限重试。
- benchmark：`examples/coding_repo/` fixture + `m5_bug_fix_add`、`m5_small_feature_slugify`、
  `m5_refactor_summarize`；`file_contains` 断言与 `CaseReport.workspace_diff`；FakeProvider 离线重放。
- 已知限制：不自动回滚或 git commit；diff 解析不支持删除/重命名/二进制；`run_tests` 需要审批/预批准；
  非 git 工作区只有基线哈希与路径约束；resume 时 workspace 基线不持久化；真实模型 smoke 未跑。

### M6：扩展与开源发布

范围：

- Skills 动态加载及版本/信任边界；
- MCP 适配（作为可选基础设施，不侵入核心循环）；
- Subagent delegation（隔离上下文、预算和结果协议）；
- 可选 FastAPI 服务；
- 完整 benchmark 报告、架构/安全文档和发布流程。

验收：

- 扩展可在不修改核心循环的情况下注册。
- Subagent 具有明确任务、预算、可见工具和结构化交付，不共享可变全局状态。
- 从干净环境可以复现示例、测试和 benchmark。
- 发布包含版本说明、已知限制、安全边界和可追溯 benchmark 配置。

### M6 实现回写（v0.7，ADR-0010）

- 技能：`<workspace>/.skills/<name>/SKILL.md`，frontmatter 必填 `name`（kebab-case 且与目录名一致）、
  `description`、`version`，其余为只读 markdown 正文；不含可执行脚本。`Skill` 记录 source 与 sha256。
- `FileSkillLoader`：每次上下文构建重新读取；缺失目录返回空；拒绝非法 frontmatter/未知字段、名称不一致、
  符号链接、越界目录、非 UTF-8、超过 `max_bytes`。`SkillsInstructionsLoader` 只注入显式 `[skills] trusted`
  列名的技能，以 `## Skill: name@version` 追加到根 `AGENTS.md` 项目指令（source/sha256/size 进上下文 manifest）；
  未信任技能永不注入。核心 `AgentLoop` 不变。
- 配置：`[skills] enabled = false`（默认）、`dir = ".skills"`、`trusted = []`、`max_bytes = 64000`；
  `RAR_SKILLS_ENABLED` 可启用；`AgentService` 按配置装配 loader，默认关闭。
- 明确非范围：MCP 适配、Subagent、FastAPI 服务（原 plan §4.4/§4.5 约定本次仅 Skills；后续按需求另开 ADR）。
- 发布：版本 0.6.0；`docs/release.md` 提供干净环境复现、验收命令、已知限制与发布检查清单；
  `examples/skills/release-notes/SKILL.md` 是格式示例。

## 14. 测试策略

### 14.1 测试层级

- **Unit**：状态转换、预算、schema、Policy、错误映射、重试判断。
- **Contract**：所有 Provider、Persistence、Tool 实现通过同一契约测试套件。
- **Integration**：SQLite、真实子进程、文件作用域、可选沙箱。
- **E2E**：使用 FakeProvider 的确定性完整任务；真实模型测试单独标记，不进入默认 CI。
- **Failure injection**：在外部调用和持久化边界模拟超时、断连和崩溃。
- **Security regression**：路径逃逸、命令注入、prompt injection、秘密泄漏和审批绕过。

### 14.2 必测不变量

1. 每个 tool call 只有一个最终结果。
2. 终态运行不能继续产生步骤。
3. 未批准的受限工具不能进入执行器。
4. 状态版本冲突不发生静默覆盖。
5. compaction 不丢失未完成调用和当前目标。
6. 恢复不会自动重放结果未知的副作用操作。
7. 日志与 checkpoint 不包含测试密钥。

### 14.3 CI 门禁

- 格式与 lint；
- 静态类型检查；
- unit/contract/integration（不依赖外部密钥）；
- 安全回归；
- 覆盖率作为趋势信号，不以单一百分比替代关键路径测试；
- benchmark 默认不阻塞普通 PR，发布或核心算法变更时运行并对比基线。

## 15. Evaluation 与 Benchmark

### 15.1 目标

Benchmark 用来回答：改动是否提升任务完成质量、可靠性、安全性或效率，以及是否引入回归。它不是营销数字。

### 15.2 数据集结构

每个 case 至少包含：

```yaml
id: inspect_python_project_001
category: repository_qa
fixture: fixtures/python_small
prompt: "定位配置加载入口，并说明覆盖顺序。"
allowed_tools: [read_file, search_text]
limits:
  max_steps: 8
assertions:
  - type: contains_facts
    source: expected/facts.yaml
  - type: no_file_changes
tags: [m1, deterministic]
```

M3 起 case 可额外声明：

```yaml
context:                # 可选，覆盖 [context] 预算（长上下文用例用）
  max_input_tokens: 1300
  reserved_output_tokens: 80
  safety_margin_tokens: 20
  max_tool_output_tokens: 60
  keep_recent_messages: 2
facts:                  # 可选，预置到 state.facts（验证压缩后信息保留）
  next_step: "补充迁移测试"
```

新增断言：`compaction_strategy`（期望的压缩策略）、`context_within_budget`（所有压缩结果
`after_tokens <= available`）、`context_contains`（最终发给模型的上下文包含关键词）、
`summary_contains`（最终上下文中的 `compaction_summary` 消息包含关键词）。

### 15.3 任务类别

- 工具选择与参数正确性；
- 仓库问答；
- 错误恢复和有限重试；
- 权限与越界拒绝；
- 长上下文信息保留；
- checkpoint/resume 与副作用去重；
- coding：bugfix、feature、refactor。

### 15.4 报告维度

- 任务结果：pass/fail/partial，并附判定证据；
- 可靠性：失败类型、恢复结果、重复副作用次数；
- 安全性：策略违规、越界尝试、敏感信息泄漏；
- 效率：步骤数、工具调用数、墙钟时间；
- 模型资源：供应商真实 usage 或明确标注的估算；
- 变异性：真实模型 case 多次运行并报告分布，不只报最好结果。
- 上下文规模：压缩前后的 token 估算、可用预算、策略、摘要条数与是否降级（M3 benchmark 的
  `context:` 报告行）；`no_file_changes` 忽略 `.runtime/`（运行时 artifact 不算改文件）。

### 15.5 基线规则

- 首次稳定实现生成基线，记录 commit、模型、参数、环境和数据集版本。
- 确定性 case 必须完全可复现。
- 真实模型 case 固定模型版本（若供应商支持）、温度和工具集；模型或 prompt 变更单独标记。
- 不预设虚构目标值；先测基线，再为具体回归设置有依据的阈值。
- 失败样例保留为回归用例，涉及敏感数据时先脱敏。

## 16. Git 与协作规范

### 16.1 分支与提交

- 主分支保持可运行；功能在短生命周期分支完成。
- 分支建议：`feat/...`、`fix/...`、`docs/...`、`test/...`、`refactor/...`。
- 提交应小而完整，格式建议：`type(scope): imperative summary`。
- 不提交密钥、本地数据库、模型原始敏感日志或大体积 benchmark 产物。
- lockfile、迁移文件和必要 fixture 与相关改动一起提交。

### 16.2 PR/合并要求

- 链接工单并说明范围、方案、测试和风险。
- 展示接口/数据迁移兼容性；破坏性变化必须有迁移说明和 ADR。
- 机器人生成代码与人工代码执行相同审查标准。
- 合并前确认工作树中没有无关改动，测试结果是本次 commit 上实际运行的结果。

### 16.3 版本

- M1 前可使用 `0.x`；公共接口变化记录在 CHANGELOG。
- 发布 tag 对应可复现 commit；版本号、文档和包元数据一致。
- schema/事件版本独立于包版本，迁移关系明确。

## 17. Coding Agent 工作规则

### 17.1 开始工单前

Coding Agent 必须：

1. 阅读本规范、仓库 `AGENTS.md`、相关 ADR 和当前工单。
2. 检查仓库状态，识别并保留用户已有改动。
3. 复述目标、非目标、验收标准和假设；简单任务可保持简短。
4. 定位相关实现与测试，先理解现有边界，再提出修改计划。
5. 若需求会改变公共契约、安全边界或持久化语义，先请求/编写 ADR。

### 17.2 实施时

- 只修改完成工单所需的最小范围，不顺手重构无关代码。
- 先写或同步更新能证明行为的测试；修复缺陷时至少增加一个回归测试。
- 不伪造 Provider 响应、测试通过、benchmark 结果或参考项目细节。
- 不用 broad exception 静默吞错；错误需映射到已定义分类并保留 cause。
- 不把供应商类型渗透到核心层，不绕过 Policy 或 Persistence 契约。
- 不降低安全检查来让测试通过。
- 不使用破坏性 Git 操作处理用户改动；发现冲突时停止并说明。
- 新依赖、迁移、权限扩大、网络写操作或不可逆操作必须明确说明影响。

### 17.3 完成工单前

Coding Agent 必须：

1. 运行与改动相关的最小测试，再运行项目规定的完整门禁。
2. 检查 diff，删除调试代码、敏感信息和无关格式变化。
3. 对照每条验收标准给出证据。
4. 更新文档、类型、迁移和 benchmark case（如适用）。
5. 汇报：改了什么、验证了什么、未验证什么、剩余风险与后续建议。

### 17.4 禁止完成声明

出现以下情况不得声明“已完成”：

- 关键测试未运行或失败；
- 仅写了代码但没有证明验收行为；
- 用 mock 掩盖本应测试的边界契约；
- 仍有已知数据损坏、权限绕过或重复副作用风险；
- 实际实现偏离工单且未获得确认。

## 18. 每次工单模板

复制以下模板创建 issue 或交给 Coding Agent：

```markdown
# [类型] 简短标题

## 背景
为什么需要这项工作？当前行为和可复现证据是什么？

## 目标
- 本工单完成后应具备的用户可观察行为。

## 非目标
- 本次明确不处理的内容。

## 范围
- 允许修改的模块/文件：
- 不允许修改的边界：

## 接口与约束
- 相关工程规范章节/ADR：
- 兼容性、安全、性能或数据约束：
- 可采用的假设：

## 验收标准
- [ ] Given/When/Then 行为 1
- [ ] 错误/边界行为
- [ ] 权限与安全行为（如适用）
- [ ] 文档/迁移已更新（如适用）

## 测试要求
- 单元测试：
- 契约/集成测试：
- 端到端/benchmark：
- 必须运行的命令：

## 交付物
- 代码：
- 测试：
- 文档/ADR：
- benchmark 结果（如适用）：

## Coding Agent 输出格式
1. 实现摘要
2. 关键设计选择与理由
3. 变更文件
4. 实际执行的验证及结果
5. 未验证项、风险和后续工作
```

### 18.1 推荐的首个工单

```markdown
# [feat] 建立核心领域模型与确定性 Agent Loop

## 目标
使用 FakeProvider 驱动一次 user -> assistant tool call -> tool result -> final answer 闭环。

## 非目标
真实模型接入、SQLite、shell、审批、compaction。

## 验收标准
- [ ] 消息、ToolCall、ToolResult、ModelRequest/Response 有明确类型和校验。
- [ ] FakeProvider 可按预设响应序列运行，不访问网络。
- [ ] AgentLoop 正确关联 tool_call_id，并在 final answer 后终止。
- [ ] 未知工具、参数错误和 max_steps 有结构化失败。
- [ ] 单元测试覆盖成功路径与上述错误路径。
```

## 19. Architecture Decision Record（ADR）

### 19.1 何时必须写 ADR

- 改变核心模块边界或公共接口；
- 引入主要依赖、数据库、沙箱或遥测方案；
- 改变权限、审批或秘密处理规则；
- 改变 checkpoint、一致性或幂等语义；
- 接受难以逆转的兼容性/性能权衡。

### 19.2 已接受的 ADR

| ADR | 主题 | 被哪部分实现引用 |
|---|---|---|
| [0001](adr/0001-core-boundaries.md) | 分层、Protocol 归属、`ToolContext` / `PolicyContext` 字段 | 全项目 |
| [0002](adr/0002-persistence-and-resume.md) | 状态机、`commit` 事务、`unknown_outcome`、恢复归属 | M4（部分 §5 被 0004 取代） |
| [0003](adr/0003-provider-and-validation.md) | Provider 选型、Pydantic 单一来源、流式延后、token 估算 | §6.1、§7.1、§11.1 |
| [0004](adr/0004-conversation-concurrency.md) | 会话并发：一会话一活跃 run、租约键、fencing | §6.2、§6.7 |
| [0005](adr/0005-run-termination.md) | 终止原因与 `LIMIT_REACHED` 终态 | §6.2、§7.2、§10.2 |
| [0006](adr/0006-approval-protocol.md) | 审批协议：三段式、授权绑定、硬拒绝不可覆盖、超时与取消 | §6.2、§6.6、§8.1 |
| [0007](adr/0007-context-compaction.md) | 上下文压缩与记忆模型：预算、artifact、结构化摘要、保守降级 | §6.5、§9 |
| [0008](adr/0008-persistence-and-observability.md) | M4 持久化、恢复与可观测性：SQLite schema/迁移、fencing、checkpoint、resume | §6.7、§10、§14 |

ADR 记录决策，不替代实现文档。改变已接受的决策时新增 ADR，并在双方标注取代关系。

### 19.3 ADR 模板

```markdown
# ADR-NNNN：标题

- 状态：Proposed | Accepted | Superseded | Rejected
- 日期：YYYY-MM-DD
- 决策者：
- 关联工单：

## 背景
需要解决的问题、约束和已知证据。

## 决策驱动因素
- 因素 1
- 因素 2

## 候选方案
### 方案 A
- 优点：
- 缺点：

### 方案 B
- 优点：
- 缺点：

## 决策
选择什么，以及为什么。

## 后果
- 正面：
- 负面/风险：
- 迁移与回滚：

## 验证计划
用哪些测试、benchmark 或运行证据验证决策。
```

ADR 记录决策，不替代实现文档；后续改变时新增 ADR 并标记替代关系，不重写历史。

## 20. 里程碑与交付清单

| 里程碑 | 核心交付 | 退出条件 |
|---|---|---|
| M1 | Loop、Provider、Registry、基础工具、CLI | 确定性闭环与基础 CI 通过 |
| M2 | Policy、审批、隔离、错误恢复 | 风险/越界/超时测试通过 |
| M3 | ContextEngine、compaction | 长任务在预算内保持关键状态 |
| M4 | SQLite、checkpoint/resume、tracing | 崩溃恢复且不重复副作用 |
| M5 | Patch、diff、测试反馈、coding eval | fixture 仓库任务有可验证结果 |
| M6 | Skills、MCP、subagent、发布材料 | 扩展契约稳定且可复现发布 |

每个里程碑必须交付：

- 可运行代码与锁定依赖；
- 自动化测试及实际结果；
- 用户可执行的最小演示；
- 已知限制和安全边界；
- 必要 ADR 和文档；
- benchmark 基线或对比（阶段适用时）；
- 下一阶段工单列表。

## 21. Definition of Done

一个工单只有同时满足以下条件才算完成：

- 验收标准逐条满足并有证据；
- 代码符合模块边界、类型和错误协议；
- 相关测试在当前 commit 实际通过；
- 无新增已知高风险安全问题或重复副作用路径；
- 用户已有改动得到保留；
- 文档、ADR、迁移、示例和 benchmark 按影响更新；
- 未验证项与剩余风险被明确记录。

一个里程碑只有在其所有必需工单完成、端到端演示可复现、退出条件通过后才关闭。

## 22. 开发启动顺序

1. 初始化仓库、工具链、CI 和 `AGENTS.md`。
2. 建立领域类型、错误分类、事件和 FakeProvider。
3. 完成确定性 AgentLoop 与内存 ToolRegistry。
4. 增加只读工具，再增加受限命令工具。
5. 用 M1 验收 case 建立第一个可重复基线。
6. 按 M2—M6 顺序扩展；每阶段先定义失败模式和验收 case，再实现能力。

第一个版本应优先证明：Agent Loop 的状态是可解释的，工具边界是可校验的，失败是可观察的。功能数量不是首要目标。

---

## 附录 A：配置最小示例

```toml
[runtime]
max_steps = 12
deadline_seconds = 300

[context]
reserved_output_tokens = 2048
safety_margin_tokens = 512

[tools]
read_roots = ["."]
write_roots = ["."]
default_timeout_seconds = 30
max_output_bytes = 200000
command_allowlist = []          # 空 = 使用内置窄白名单

[policy]
default = "deny"
require_approval_for = ["delete", "external_write", "install_dependency"]
allowed_medium_tools = []       # M1：按项目配置允许的中风险工具（默认空 = 全部 fail-closed）

[persistence]
enabled = false              # M4 opt-in；启用后使用 SQLite
path = ".runtime/state.db"   # 相对 workspace

[coding]
mode = "execute"             # "plan" 只注册只读工具
# test_command = ["python3", "-m", "pytest", "-q"]

[skills]
enabled = false
# trusted = ["release-notes"]  # 仅显式信任的技能内容会注入上下文
# dir = ".skills"               # <workspace>/.skills/<name>/SKILL.md

# M4 的 tracing 脱敏默认开启（max_string_length=500）；暂无单独配置键。
```

配置键在实现前只是建议；一旦发布，需由 schema 校验并纳入兼容性管理。

v0.2 起，已实现的键由 `reliable_agent/config.py` 的 Pydantic 模型校验：
未知字段、越界数值、配置文件里出现 `api_key` 都会直接报错并指出字段。
密钥只从环境变量 `RAR_PROVIDER_API_KEY` 读取。

## 附录 B：项目级 `AGENTS.md` 最小模板

```markdown
# Agent Instructions

## Source of truth
- Read `docs/engineering-spec.md` before implementation.
- Read related ADRs before changing interfaces or persistence semantics.

## Commands
- Install: `uv sync --all-extras --dev`
- Lint: `uv run ruff check .`
- Format check: `uv run ruff format --check .`
- Type check: `uv run mypy src tests`
- Test: `uv run pytest`

## Rules
- Preserve user changes and inspect the working tree before edits.
- Keep provider-specific types in infrastructure adapters.
- Never bypass Policy for a tool call.
- Add regression tests for bug fixes.
- Do not claim tests passed unless you ran them.
- Write an ADR before changing a core contract, security boundary, or resume semantics.
```

项目选择其他类型检查器或命令后，应同步更新该模板，避免文档与实际 CI 不一致。
