# 架构与需求分解

> 状态：v0.1（2026-11-11，T2 完成后）
> 上游：[engineering-spec.md](./engineering-spec.md)（契约）→ [adr/](./adr/)（决策）→ 本文（结构视图）
> 本文回答两件事：**系统长什么样**、**需求被拆到了哪里**。排期与验收标准见 [plan.md](./plan.md)。

![分层架构与工单进度](./architecture-overview.png)

> 图片由 `scripts/render_architecture.py` 生成，改完布局重跑即可：`python3 scripts/render_architecture.py`

---

## 1. 分层与依赖规则

```text
┌──────────────────────────────────────────────────────────────┐
│ interfaces/      CLI · 事件查看器 · (M6) HTTP API             │  只做输入输出转换
└───────────────────────────┬──────────────────────────────────┘
                            │ 构造注入
┌───────────────────────────▼──────────────────────────────────┐
│ application/     AgentLoop · Policy · ContextEngine          │  编排与决策
└───────────────────────────┬──────────────────────────────────┘
                            │ 只依赖 Protocol 与实体
┌───────────────────────────▼──────────────────────────────────┐
│ domain/          实体 · 状态机 · 错误 · 事件 · Protocol       │  纯数据，仅标准库
└───────────────────────────▲──────────────────────────────────┘
                            │ 实现 Protocol
┌───────────────────────────┴──────────────────────────────────┐
│ infrastructure/  Provider · 工具 · Persistence · Sandbox     │  翻译外部世界
└──────────────────────────────────────────────────────────────┘
```

四条硬规则（ADR-0001，由测试守卫）：

| # | 规则 | 守卫 |
|---|---|---|
| 1 | `domain` 不得 import 外层，也不读环境变量/系统时间 | `tests/unit/test_domain_purity.py` |
| 2 | Protocol 在 `domain`，实现类不得与 Protocol 同名 | 代码评审 |
| 3 | 组件全部构造函数注入，无全局单例 | 代码评审 + 测试内不出现单例 |
| 4 | 供应商专有类型只能出现在 `infrastructure/providers/` | `AGENTS.md` 规则 + T7 契约测试 |

## 2. 单次运行的数据流

```text
CLI ──ConversationState + RunLimits──▶ AgentLoop.run()
                                         │
   ① state.start() / resume()            │  emit run.started
   ② 循环直到终态 ┌───────────────────────┘
      │
      ├─ state.begin_step() ──────────────────────────▶ step++
      ├─ ContextEngine.prepare(state, budget) ────────▶ PreparedContext（M1 直通，M3 裁剪压缩）
      ├─ emit model.requested(request_id)
      ├─ ModelProvider.complete(ModelRequest) ────────▶ ModelResponse
      ├─ emit model.responded(usage)
      │
      ├─ 无 tool_calls ───────────────────────────────▶ state.complete() → run.completed
      │
      └─ 逐个 tool_call:
            ├─ emit tool.proposed
            ├─ Policy.evaluate(call, PolicyContext) ──▶ allow / deny / require_approval
            │     └─ require_approval → state.wait_for_approval() → 进程内挂起（M2）
            ├─ ToolRegistry.invoke(call, ToolContext) ▶ ToolResult
            ├─ state.append_message(role="tool", tool_call_id=call.id)
            └─ emit tool.completed(status, duration_ms)
```

**核心不变量**（规范 §6.2）：一条 assistant 工具调用必须有且只有一条 `tool_call_id` 相同的
`role="tool"` 消息。这条不变量在 T4 用测试固定，M4 再用 `tool_call` 表的唯一索引兜底。

**终止原因**是枚举而不是布尔：`final_answer / max_steps / max_tool_calls / deadline /
cancelled / failed`。任何"退出"都必须能映射到其中之一（规范 §6.2）。

## 3. 状态机

### 3.1 运行（T2 已实现，ADR-0002）

```text
CREATED ──start──▶ RUNNING ──complete────────▶ COMPLETED
   │                  │  ▲
   │                  │  └──resolve_approval──┐
   │                  │                      │
   │                  ├──wait_for_approval──▶ WAITING_APPROVAL
   │                  │   (自反：多个待审批)      │
   │                  ├──reach_limit────────────┼──▶ LIMIT_REACHED
   │                  ├──fail────────────────────┼──▶ FAILED
   │                  └──cancel──────────────────┴──▶ CANCELLED
   └──cancel──▶ CANCELLED

RUNNING ──resume──▶ RUNNING     # 崩溃后的原地重入，仅此一处自反
终态：COMPLETED / LIMIT_REACHED / FAILED / CANCELLED，不可再进入 RUNNING
```

`LIMIT_REACHED` 是 ADR-0005 引入的：预算耗尽既不是成功也不是失败，单独成态才能让
监控与 M4 的恢复判断不被污染。

两个容易踩的细节：

- `WAITING_APPROVAL` **不能**直接完成，必须先 `resolve_approval()`（测试已固化）。
- 恢复不是"终态重入"：崩溃时状态仍是 `RUNNING`、进程已消失，因此是 `RUNNING → RUNNING`。

### 3.2 会话并发（ADR-0004）

```text
conversation（lineage root）同一时刻只有一个活跃 run
  ├─ 第二个 run() ─────────────────▶ ConversationBusyError（fail-closed，不排队）
  ├─ 用户追加输入 ─────────────────▶ M2：steer 注入当前 run，不新开 run
  └─ 需要并行 ─────────────────────▶ 新 conversation（M5 可用 parent_conversation_id 分支）
```

租约键是 `conversation_id` 而不是 `run_id`：压缩/重置会把物理 transcript 轮换成新的
session id，但逻辑会话不变，否则压缩一次就丢锁。

### 3.3 工具调用（M4 落库，规范 §10.2）

```text
PROPOSED ──▶ APPROVAL_PENDING ──▶ APPROVED ──▶ CLAIMED ──▶ RUNNING ──┬──▶ SUCCEEDED
                  │                                                  ├──▶ FAILED
                  └──▶ DENIED（终态）                                 └──▶ UNKNOWN_OUTCOME（转人工）
```

`CLAIMED` 是幂等边界：`claim_tool_call` 决定"这是我的调用"，重复 claim 只返回既有状态，
永不二次执行。`UNKNOWN_OUTCOME` 只允许恢复流程写入，工具实现不得返回（ADR-0002 §2）。

## 4. 持久化边界

M1–M3 用内存实现，M4 切 SQLite；两者的接口在 domain 就已经固定为 `commit()`（ADR-0002 §1）。

并发由 `ConversationGuard`（ADR-0004）守护：同一会话同一时刻只有一个活跃 run，
第二个请求 fail-closed 抛 `ConversationBusyError`；M4 起租约落库，并在每次 `commit()`
的事务内做 fencing——失去租约的写者再也不能写入。

```text
M1–M3    ConversationState（内存）  +  EventSink（内存列表）
M4       SQLite：单事务内完成 版本校验 + 状态写入 + 事件追加
```

M4 表设计草案（仅供评审，正式版随 M4 工单定稿）：

| 表 | 关键列 | 作用 |
|---|---|---|
| `conversation` | `id`, `created_at` | 会话根 |
| `run` | `id`, `conversation_id`, `parent_run_id`, `status`, `step`, `version` | 运行状态与乐观锁 |
| `message` | `id`, `run_id`, `role`, `content`, `tool_call_id`, `created_at` | 会话消息 |
| `event` | `id`, `run_id`, `step`, `type`, `timestamp`, `payload` | 可重放的事件流 |
| `tool_call` | `call_id`(PK), `run_id`, `tool_name`, `args_digest`, `state`, `attempts` | 去重与恢复 |
| `approval` | `approval_id`, `run_id`, `tool_call_id`, `args_digest`, `scope` | 审批绑定 |
| `conversation_turn_lease` | `conversation_id`(PK), `holder`, `acquired_at`, `expires_at` | 一会话一活跃 run，含 fencing（ADR-0004） |
| `compaction` | `run_id`, `manifest`, `created_at` | M3 压缩记录 |

---

## 5. 需求分解

### 5.1 目标 → 里程碑

规范 §2.1 的八条目标，逐条落到交付物：

| # | 目标 | 承担里程碑 | 当前状态 |
|---|---|---|---|
| 1 | 可运行、可测试的模型—工具循环 | M1（T3、T4） | 进行中，领域类型已就位 |
| 2 | 解耦模型接入/循环/工具/上下文/策略/持久化/追踪 | M1→M4 逐个引入 | `domain/protocols.py` 已建容器 |
| 3 | 工具参数、超时、取消、权限、错误、结果大小治理 | M1 部分 + M2 | 错误分类已完成（T2） |
| 4 | 上下文预算、裁剪与结构化压缩 | M3 | 未开始 |
| 5 | checkpoint/resume 与副作用恢复语义 | M4 | 语义已在 ADR-0002 定稿 |
| 6 | Coding Agent 闭环 | M5（stretch） | 未开始 |
| 7 | 可复现测试与 benchmark | M1 种子 + M3/M5 扩展 | 测试框架就位（167 用例） |
| 8 | 可学习、可展示的开源工程 | M6（stretch） | 私仓先行，文档体系已建 |

### 5.2 能力域分解（11 个域）

| 域 | 能力 | 里程碑 | 工单 | 状态 |
|---|---|---|---|---|
| A 领域模型 | 实体、状态机、错误、事件、上下文 | M1 | T2 | ✅ |
| B 模型接入 | Provider 协议、FakeProvider、OpenAI 兼容 | M1 | T3 ✅、T7 ✅ | ✅ |
| C 循环与状态机 | AgentLoop、终止原因、取消、配对 | M1 | T4 ✅ | ✅ |
| D 工具系统 | Registry、只读工具、受限命令、patch | M1/M2/M5 | T5 ✅、T6 ✅、(M5 patch) | 🟡 |
| E 策略与安全 | 风险分层、审批、路径作用域、注入边界 | M2 | M2-T1…T7 ✅ | ✅ |
| F 上下文工程 | 预算、裁剪、artifact、摘要压缩 | M1 最小 / M3 | (M1 预算检查) / M3 | ⬜ |
| G 持久化与恢复 | commit、claim、lease、resume | M4 | M4 工单组 | ⬜ |
| H 可观测性 | 事件流、脱敏 tracing、run 查看 | M1/M4 | T4（事件） / M4 | ⬜ |
| I 接口层 | CLI、配置、事件查看器、API | M1/M4/M6 | T8 ✅、M4、M6 | 🟡 |
| J 评测 | YAML case、runner、基线 | M1 种子 / M3/M5 | T8 ✅ 种子 | 🟡 |
| K 工程与协作 | 工具链、CI、ADR、规范回写 | M1 | T1 ✅、T9 | 🟡 |

### 5.3 规范章节覆盖矩阵

| 规范章节 | 落点 | 状态 |
|---|---|---|
| §5 核心领域模型 | T2 | ✅ |
| §6.1 ModelProvider | T3 协议 + T7 真实适配器 | ✅ |
| §6.2 AgentLoop | T4 | ✅ |
| §6.3 ToolRegistry | T5 | ✅ |
| §6.4 ConversationState | T2（字段与方法）/ M4（乐观锁） | 🟡 |
| §6.5 ContextEngine | 类型、估算器、组装、工具输出裁剪、结构化摘要与降级 ✅ | ✅ |
| §6.6 Policy | 固定判定顺序、授权绑定、硬拒绝不可覆盖、预批准 | ✅ |
| §6.7 Persistence | M4 | ⬜ |
| §6.8 Tracing | T4 事件 / M4 脱敏后端 | ⬜ |
| §7.1 工具定义 | T5 | ✅ |
| §7.2 工具结果 | T2 | ✅ |
| §7.3 错误分类 | T2 | ✅ |
| §7.4 重试规则 | M2（工具）/ T7（模型） | ⬜ |
| §8.1 风险分层 | M2 | ⬜ |
| §8.2 文件系统 | T5 读根 + 敏感文件 / M2 写路径与 patch | 🟡 |
| §8.3 Shell/进程 | 白名单、无 shell、进程组清理、超时与重试；沙箱接口 + 显式降级 | 🟡 容器未实现 |
| §8.4 网络与秘密 | **无工单**（见 §6 缺口） | ❌ |
| §8.5 Prompt injection | M2 | ⬜ |
| §9 上下文与压缩 | M3（预算、裁剪、摘要、降级、长上下文 benchmark） | ✅ |
| §10 Checkpoint/Resume | ADR-0002 已定 / M4 实现 | 🟡 |
| §11 技术栈 | T1 | ✅ |
| §12 目录树 | 已按实际结构回写（v0.2） | ✅ |
| §14.1 测试层级 | unit✅ / contract✅ / integration✅ / e2e✅ / failure（审批，M2）✅；崩溃注入 M4 | 🟡 |
| §14.2 七条不变量 | 见 §5.4 | 🟡 |
| §14.3 CI 门禁 | T1 | ✅ |
| §15 Benchmark | T8 种子（5 类断言）/ M3、M5 扩展 | 🟡 |
| §16 Git 协作 | 已执行 | ✅ |
| §17 Agent 工作规则 | `AGENTS.md` | ✅ |
| §19 ADR | 0001–0005，含索引与取代关系 | ✅ |

### 5.4 §14.2 七条不变量的落点

| # | 不变量 | 落地工单 | 现状 |
|---|---|---|---|
| 1 | 每个 tool call 只有一个最终结果 | T4（配对测试）+ M4（唯一索引） | 🟡 T4 侧已测 |
| 2 | 终态运行不能继续产生步骤 | T2 | ✅ 已测 |
| 3 | 未批准的受限工具不能进入执行器 | M2 | ⬜ |
| 4 | 状态版本冲突不发生静默覆盖 | M4 | ⬜ |
| 5 | compaction 不丢失未完成调用与当前目标 | M3 | ⬜ |
| 6 | 恢复不会自动重放结果未知的副作用 | M4 | ⬜ |
| 7 | 日志与 checkpoint 不含测试密钥 | T7 + M4 | ⬜ |

### 5.5 工单依赖

```text
T1 ✅ ─▶ T2 ✅ ─┬─▶ T3 ─┐
                └─▶ T5 ─┴─▶ T4 ─┬─▶ T6 ─┐
                        T3 ─▶ T7 ────────┴─▶ T8 ─▶ T9
```

M2 起每个里程碑开工前，先按 §18 模板把范围展开成工单，再动代码。

---

## 6. 当前未被任何工单覆盖的需求（缺口）

这些是 T1–T2 完成后暴露出来的空洞，建议在 M2 规划时一并处置：

| # | 缺口 | 影响 | 建议 |
|---|---|---|---|
| 1 | 容器/沙箱适配器（§8.3）无工单 | M2 验收要求"沙箱不可用必须显式失败"，但没有实现可失败 | M2 里做**接口 + 显式 unavailable 状态**，容器实现降为可选 extra |
| 2 | 网络工具与域名白名单（§8.4）无工单 | 规范要求 M1 不提供通用网络工具，但从未安排后续 | 明确"暂不实现"，写进 README 已知限制，避免默认遗忘 |
| 3 | token 估算器无工单，但 T4 就需要做预算检查 | T4 可能被迫临时估算 | 把 `heuristic-v1`（ADR-0003 §5）提前到 T4，M3 再扩展 |
| 4 | `ArtifactStore` 只有协议没有实现 | M3 裁剪后无处可取回原文 | 归入 M3 第一个工单 |
| 5 | `docs/security.md`、`docs/benchmarks.md`、`CHANGELOG.md` | §12 目录要求，M6 发布依赖 | 随 M2（安全）与 T8（benchmark）补，不单独排期 |
| 6 | `application/services.py`（装配层）只在 T8 隐含 | 依赖注入的组装点没有明确归属 | T8 显式包含，避免 CLI 里直接 new |
| 7 | ~~同一会话能否并发多个 run~~ | **已关闭**：ADR-0004 定为一会话一活跃 run，第二请求 fail-closed | `ConversationGuard` 已实现（M1 内存版），M4 换 SQLite 租约 |
| 8 | Security regression / failure injection 测试目录未建 | §14.1 要求，M2/M4 才用到 | 开工时创建，不提前建空目录 |

## 7. 里程碑时间估算

仅为量级参考，不是承诺；实际以每个里程碑的退出条件为准。

| 里程碑 | 剩余工作量（估） | 关键风险 |
|---|---|---|
| M1 | 4–6 个专注工作段（T3→T5→T4→T6/T7→T8） | 循环与工具边界的正确性 |
| M2 | 约 1 周 | 审批语义与进程内限制的诚实表达 |
| M3 | 约 1 周 | 压缩不丢关键状态的可验证性 |
| M4 | 约 1.5 周 | claim/lease 的并发正确性 |
| M5/M6 | stretch，未估 | 范围可能失控 |
