# ADR-0007：上下文压缩与记忆模型（M3）

- 状态：Accepted
- 日期：2026-12-15
- 决策者：项目维护者
- 关联工单：M3-T1…T6（见 `docs/plan.md` §4.2）
- 关联章节：规范 §6.5、§9、§15；ADR-0003 §5（token 估算器）
- 关系：本 ADR 补齐 M1/M2 遗留的"上下文预算缺失"；不改动 ADR-0001…0006 的决议

## 背景

M1/M2 的 `DefaultAgentLoop._call_model` 把 `state.messages` **全量**发给模型：

```python
ModelRequest(messages=tuple(state.messages), tools=self._tools.schemas(), ...)
```

这带来四个问题：

1. **没有预算**：消息与工具 schema 不断增长，迟早超出模型上下文窗口；
2. **没有裁剪**：大工具输出虽然按字节截断，但仍会原样留在历史里；
3. **没有摘要**：旧内容无法压缩，`ConversationState.summary` 只在运行结束时写入，
   不是上下文压缩的产物；
4. **没有分层**：项目指令（`AGENTS.md`）从未被加载进上下文。

规范 §9 已经给了目标形态（上下文分层、预算公式、分阶段压缩、压缩不变量），
但没有定下三个实现选择：**摘要由谁生成、artifact 存在哪里、压缩到什么程度停**。
本 ADR 定这三件事，并按 plan §4.2 把 `AGENTS.md` 加载与工具输出裁剪纳入范围。

## 决策驱动因素

- **可离线测试**：核心测试不联网，压缩行为必须能用 FakeProvider 确定性验证。
- **不静默丢信息**：压缩失败要么显式报错，要么走保守降级并留下 manifest。
- **审计可追溯**：摘要不替代原始消息/artifact，manifest 要能回答"哪些被压缩了"。
- **策略可替换**：token 估算、摘要生成、artifact 存储都是可注入的接口。
- **不引入 M4 依赖**：M3 还没有 SQLite，压缩产物只能放在内存或工作区 `.runtime/`。

## 候选方案

### 摘要由谁生成

| 方案 | 优点 | 缺点 |
|---|---|---|
| A：用同一个 Provider 再调一次模型总结 | 语义质量好 | 额外调用与成本；总结请求本身也可能超预算；可能编造，需要校验；破坏离线确定性测试 |
| **B：规则式结构化提取（默认）** | 确定性、可离线、零额外成本 | 语义弱于模型总结，可能丢失细节 |
| C：混合（规则提取 + 可选模型润色） | 灵活 | M3 复杂度翻倍，接口先要定两种输出契约 |

**决定：M3 采用方案 B，并定义 `Summarizer` 协议作为可替换点。** 以后引入模型总结
需要新 ADR——因为它会带来"总结调用本身的预算与失败语义"这一新问题。

### Artifact 存储

| 方案 | 优点 | 缺点 |
|---|---|---|
| **A：文件系统，内容寻址，放在 `<workspace>/.runtime/artifacts/`** | 简单、可追溯、`.runtime/` 已在 `.gitignore` 里；M4 可迁移到 SQLite | 占用工作区磁盘；需要路径/引用格式校验 |
| B：纯内存 dict | 测试方便 | 进程退出即丢，无法追溯 |
| C：SQLite | 持久 | M4 才有持久化层 |

**决定：A 为上产实现，测试用内存版实现同一协议。** 引用格式 `artifact:<sha256>`（64 位十六进制）。

### 压缩到什么程度停

**决定**：按顺序执行直到估算值 ≤ 可用预算，或到达第 4 步仍超预算则显式失败：

```text
1. 裁剪超限的工具输出（存 artifact，消息留首尾片段 + 引用）
2. 跳过"确定性裁剪"（plan 已定：收益低、规则复杂；需新 ADR 才引入）
3. 结构化摘要旧消息（保留锚点 + 最近窗口 + 摘要消息）
4. 保守降级：只保留锚点与尽可能新的完整消息；manifest 标 degraded
   → 仍超预算 → 抛 ContextBudgetExceeded（显式错误，不静默丢消息）
```

## 决策

### 1. 预算与估算器

- `可用输入预算 = max_input_tokens - reserved_output_tokens - safety_margin_tokens`
- **工具 schema、system 指令、消息全部计入输入**。
- 估算器可替换：

```python
class TokenEstimator(Protocol):
    version: str
    def estimate(self, text: str) -> int: ...
```

默认 `heuristic-v1`（ADR-0003 §5）：

```text
estimated = ceil(ascii_chars / 4 + cjk_chars / 1.5) + 4 * message_count
```

- 所有 manifest 必须记录 `{"estimator": "heuristic-v1", "is_estimate": true}`。
- 配置（`[context]`）：

```toml
[context]
max_input_tokens = 128000
reserved_output_tokens = 2048
safety_margin_tokens = 512
max_tool_output_tokens = 2000   # 单条工具输出超过此值即裁剪为 artifact 引用
keep_recent_messages = 6        # 结构化摘要时保留的最近消息数
```

### 2. ContextEngine 的输入输出与纯度

按规范 §6.5 的协议，不改签名：

```python
class ContextEngine(Protocol):
    async def prepare(self, state: ConversationState, budget: ContextBudget) -> PreparedContext: ...
```

实现 `DefaultContextEngine` 额外通过构造函数注入：估算器、`Summarizer`、
`ArtifactStore`、项目指令加载器、工具 schema 提供者（用于计入工具 token）。

- `prepare()` **是纯函数**：只读 `state`，不改 `state.messages`、不写文件系统以外的东西
  （artifact 除外，那是它显式的副作用），不产生事件。
- 每次模型调用前由循环调用一次；返回的 `PreparedContext.messages` 才发给模型。
- `ConversationState.messages` 保留完整历史，作为审计与未来持久化的权威日志。
- 若 `compaction_applied=True`，循环写一条 `context.compacted` 事件，
  attributes 携带 manifest（只含摘要/ID，不含被压缩的原文）。

### 3. 上下文分层与项目指令

按规范 §9.1 的优先级组装（高到低）：

```text
1. Runtime 安全与行为指令（常量文本）
2. 项目指令 AGENTS.md（从 workspace 根的受信路径加载，记录来源与 sha256）
3. 当前用户目标（最后一条 user 消息）
4. 结构化运行状态（summary / facts）
5. 最近对话与工具交互
6. 历史摘要（由压缩生成）
```

- **项目指令只从受信路径加载**：M3 只加载 workspace 根目录的 `AGENTS.md`；
  记录 `source` 与内容 `sha256`、大小上限（防止单个指令文件撑爆预算）。
- **嵌套 `AGENTS.md` 的优先级规则不在 M3 范围**（需要定义"文件作用域"与
  "父子覆盖"语义）；作为已知限制写入规范 §9.1 与 `docs/benchmarks.md`。
- 加载到的 system 消息由 `PreparedContext` 组装，不改写 `state.messages`。

### 4. 工具输出裁剪（第 1 阶段）

- 触发：单条 `role="tool"` 消息的估算 token 超过 `max_tool_output_tokens`，
  或整体超预算。
- 动作：把完整内容写入 `ArtifactStore`（内容寻址），消息内容替换为
  "首 `N` 字符 + 省略标记 + artifact 引用 + 尾 `N` 字符"，metadata 标
  `{"pruned": true, "artifact_ref": "...", "truncated": true}`。
- 原消息不删除（仍作为锚点在必要时保留），但不再把完整内容放进上下文。

### 5. 结构化摘要（第 3 阶段）

`Summarizer` 协议：

```python
class Summarizer(Protocol):
    version: str
    async def summarize(self, state: ConversationState, messages: Sequence[Message]) -> SummaryFields: ...
```

M3 默认实现 `DeterministicSummarizer`，字段与规范 §9.4 对齐：

```python
@dataclass(frozen=True)
class SummaryFields:
    goal: str                     # 当前目标与验收标准
    completed: list[str]          # 已完成工作
    files_changed: list[str]      # 文件修改与关键符号
    decisions: list[str]          # 重要决策及理由
    open_issues: list[str]        # 未解决问题
    failed_attempts: list[str]    # 失败尝试
    next_step: str                # 下一步
    pending_calls: list[str]      # 必须保留的工具调用/审批状态
```

- 只从**已发生的事实**提取（消息、`state.facts`、工具调用的 `tool_call_id`/参数、
  错误码），不得凭空推断；没有信息的字段为空列表，而不是编造。
- 摘要作为一个合成的 `role="system"` 消息插入（`metadata={"kind": "compaction_summary",
  "summary_version": "structured-v1"}`），说明这是压缩产物。
- 摘要失败（异常、字段校验不通过）→ 进入第 4 阶段保守降级，manifest 标
  `degraded=true` 并写 `reason`。

### 6. 锚点与不可丢弃内容

- 所有 leading `system` 消息（runtime/project 指令）；
- 最后一条 `role="user"` 消息（当前目标）；
- 未完成的 assistant 工具调用（有 `tool_calls` 但没有对应 `role="tool"` 结果）
  及其后续，成对保留；
- 最近窗口 `keep_recent_messages` 条消息，且不拆开 assistant 调用与它的结果对；
- 最新错误（最近一条工具错误结果）与 `state.pending_approval`；
- `state.facts` 中的结构化事实（进入摘要，不被丢弃）。

### 7. 记忆模型（与持久化的边界）

```text
工作记忆  state.messages / summary / facts          （当前 run；M3 可压缩）
事件记忆  RuntimeEvent + artifact 引用               （M4 落 SQLite）
程序性记忆 AGENTS.md / 工具定义 / 策略配置          （受信路径加载）
```

- M3 **不做**长期人格记忆、RAG、向量索引（规范 §2.2 非目标）。
- M3 **不做**跨进程记忆；`state` 与压缩产物仍在进程内（`.runtime/` 的 artifact 除外），
  M4 再把快照/事件/manifest 落库并支持 resume。

## 后果

- 正面：上下文有确定性的预算与上限；大输出不再污染上下文；压缩有 manifest 可追溯；
  摘要/估算器/artifact 都可替换；离线可测。
- 负面/风险：
  - 确定性摘要语义弱，可能丢细节——M3 的 benchmark 要报告信息保留情况，不只看 token 减少；
  - 每次模型调用都重新计算压缩（纯函数），大历史下 CPU 成本增加；若成为瓶颈，
    后续加缓存需新 ADR；
  - artifact 存在工作区 `.runtime/` 下，需注意保留策略与磁盘占用；
  - 嵌套 `AGENTS.md` 未实现，是明确的已知限制。
- 迁移与回滚：全部是新增模块，`CustomContextEngine` 可退化为 `PassthroughContextEngine`；
  配置项默认值保持现有行为兼容。

## 验证计划

| 层 | 测试 | 断言 |
|---|---|---|
| 单元 | `heuristic-v1` 估算 | ASCII / CJK / 空串 / 单调性；manifest 标记估算器版本 |
| 单元 | artifact store | 内容寻址、引用解析、越界引用拒绝、文件不存在报错 |
| 单元 | 预算计算 | `available = max - reserved - safety`；工具 schema 计入估算 |
| 单元 | 项目指令加载 | 只读受信路径；记录来源与 sha256；大小上限；文件缺失不报错 |
| 单元 | 工具输出裁剪 | 超限输出存 artifact；消息保留首尾片段；引用正确；原内容可取回 |
| 单元 | 结构化摘要 | 字段与 §9.4 对齐；不编造；锚点保留；manifest 记录范围 |
| 单元 | 保守降级 | 摘要抛异常 → degraded manifest；仍超预算 → `ContextBudgetExceeded` |
| 集成 | 超长会话可继续 | 在预算内完成响应；未完成调用与当前目标未丢 |
| 集成 | 压缩前后一致性 | 压缩后任务状态（目标/文件变化/未决调用）与压缩前一致 |
| 集成 | 事件 | `context.compacted` 事件携带 manifest，不含原文 |

## 已知限制（写入规范与 benchmark 文档）

- 模型总结式压缩不在 M3；`Summarizer` 协议已预留。
- 确定性裁剪（规范 §9.4 第 2 阶段）不在 M3。
- 嵌套 `AGENTS.md` 不在 M3。
- 周期性与用户显式触发的压缩不在 M3；只在"预计超预算"时触发。
