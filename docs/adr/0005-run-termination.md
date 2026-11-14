# ADR-0005：终止原因与 `LIMIT_REACHED` 终态

- 状态：Accepted
- 日期：2026-11-14
- 决策者：项目维护者
- 关联工单：T4（AgentLoop）
- 关联章节：规范 §6.2、§6.4、§13 M1；ADR-0002 §3（状态转换表）
- 关系：在 ADR-0002 §3 的转换表中**追加** `RUNNING -> LIMIT_REACHED` 与
  `WAITING_APPROVAL -> LIMIT_REACHED`，并把 `LIMIT_REACHED` 计入终态

## 背景

T4 要区分六种终止原因：`final_answer` / `max_steps` / `max_tool_calls` / `deadline` /
`cancelled` / `failed`。但 ADR-0002 定的运行状态只有四个终态候选：

```text
COMPLETED | FAILED | CANCELLED
```

"达到步骤上限"该落到哪？两种现有选择都不成立：

- 落到 `COMPLETED`：监控与用户都会把它读成"任务完成"，而实际上任务可能只做了一半。
  M4 的恢复策略也会误判——`COMPLETED` 的 run 不该被 resume，但超步的 run 恰恰值得续做。
- 落到 `FAILED`：把"预算用完"和"出错了"混为一谈。两者需要的处置完全不同：
  前者调大预算或换策略，后者要看错误码与调用栈。M4 的"unknown_outcome 转人工"逻辑
  也会被无关的失败噪音污染。

所以需要一个独立的终态。

## 决策驱动因素

- 终止原因必须是可机器判定的枚举，不能靠 `summary` 里的自然语言。
- 状态机是契约：新增状态必须进转换表并有穷举测试守护。
- 不能为了省事把语义压扁——这层信息在 M4 的 resume 决策里会加倍付利息。

## 候选方案

### 方案 A：新增 `LIMIT_REACHED` 终态

- 优点：语义准确；`COMPLETED` 只表示"模型给出了最终答复"；`FAILED` 只表示"出错了"。
- 缺点：状态机多一个状态，需要更新转换表、穷举测试与文档。

### 方案 B：复用 `FAILED`，用 `error_code` 区分

- 优点：不改状态机。
- 缺点：`FAILED` 的含义被稀释；统计"失败率"时无法排除预算用完的情况；
  M4 需要额外规则区分"可续做的失败"与"真失败"。

### 方案 C：复用 `COMPLETED`，只在 `RunResult` 里带原因

- 优点：改动最小。
- 缺点：持久化的状态本身具有误导性；只看 `run.status` 的消费方（事件查看器、监控）会读错。

## 决策

采用方案 A。

### 1. 状态机追加一个终态

```text
RUNNING           -> LIMIT_REACHED
WAITING_APPROVAL  -> LIMIT_REACHED   （审批期间超时/取消预算耗尽）
LIMIT_REACHED     -> （无出边，终态）
```

`LIMIT_REACHED` 是终态，与 `COMPLETED` / `FAILED` / `CANCELLED` 同级。
要接着做，就开新的 run（M4 的 `parent_run_id` 记录关联），不把终态改回 `RUNNING`。

### 2. `RunResult.termination` 与状态的固定映射

| `termination` | 运行状态 | 含义 |
|---|---|---|
| `final_answer` | `COMPLETED` | 模型给出了不带工具调用的答复 |
| `max_steps` | `LIMIT_REACHED` | 步骤预算耗尽 |
| `max_tool_calls` | `LIMIT_REACHED` | 工具调用预算耗尽 |
| `deadline` | `LIMIT_REACHED` | 墙钟预算耗尽 |
| `cancelled` | `CANCELLED` | 用户或调用方取消 |
| `failed` | `FAILED` | Provider / 内部错误 |

映射由 `RunResult` 的构造校验与测试双重保证。

### 3. 事件类型追加 `run.limit_reached`

`EventType` 增加 `RUN_LIMIT_REACHED = "run.limit_reached"`，作为该终态的收尾事件。
旧的 `run.completed` / `run.failed` / `run.cancelled` 语义不变。

### 4. 预算耗尽时仍需完成工具配对

达到 `max_tool_calls` 或 `deadline` 时，assistant 消息里可能还有未执行的调用。
为守住"每条工具调用必须有且只有一条结果"（规范 §6.2），这些调用会得到
`status=cancelled`、`error.code=cancelled` 的**合成结果**，消息内容明确写"未执行：预算耗尽"。
不允许留悬空调用，也不允许假装执行过。

## 后果

- 正面：`RunResult.termination` 与 `run.status` 一一对应，事件、状态、结果三处一致；
  失败率统计不再被预算耗尽污染；M4 可以按状态决定"是否值得续做"。
- 负面/风险：多一个状态，转换表、穷举测试、架构文档、事件查看器都要同步；
  外部消费方（未来 API）需要认识这个新值。这是可接受的单向增加。
- 迁移与回滚：尚无持久化数据，无迁移成本。若将来要合并回 `FAILED`，
  需要把 `termination` 冗余进 `run` 表，属于破坏性变更，需新 ADR。

## 验证计划

- `tests/unit/test_domain_state.py`：穷举转换表包含 `LIMIT_REACHED`，且它是终态。
- `tests/unit/test_agent_loop.py`：四种预算/取消路径分别断言 `termination` 与 `state.status` 的映射。
- `tests/unit/test_agent_loop.py`：预算耗尽时未执行调用仍有配对结果，且内容标注"未执行"。
