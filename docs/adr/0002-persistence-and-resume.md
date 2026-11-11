# ADR-0002：状态机、持久化事务语义与副作用恢复

- 状态：Accepted
- 日期：2026-11-11
- 决策者：项目维护者
- 关联工单：T2（状态枚举）、T4（终止原因）、M2（审批）、M4（commit / claim / resume）
- 关联章节：规范 §6.2、§6.4、§6.7、§7.2、§10
- 部分取代：**§5 的租约键与 TTL 已被 [ADR-0004](./0004-conversation-concurrency.md) 取代**（键由 `run_id` 改为 `conversation_id`，TTL 300s，并增加事务内 fencing）。本文保留原决议以记录演化过程。

## 背景

规范 v0.1 中有三处语义无法直接实现：

1. **事务边界无法表达**：§6.7 要求"事件追加和关键状态更新应在可行范围内共用事务"，但接口是 `save(state, expected_version)` 与 `append_event(event)` 两个独立调用，实现者只能二选一：要么状态与事件不同步，要么在 `Persistence` 之外偷偷开事务。
2. **`unknown_outcome` 无处安放**：§10.2 与 §10.3 反复依赖"结果未知"这一状态，但 §7.2 的 `ToolResult.status` 枚举里没有它。
3. **审批时序矛盾**：§6.2 要求"等待审批后恢复原调用"，但审批在 M2、持久化在 M4。M2 时不存在跨进程恢复能力，若不明确边界，M2 会写出一个假装能恢复的实现。
4. `ConversationState.status` 声明为裸 `str`，但 §6.2 定义了明确状态机，无枚举则无法校验转换。

## 决策驱动因素

- 副作用最多执行一次是硬要求（§14.2 不变量 1、6），不能靠"看起来没执行完"来推断。
- 崩溃恢复必须能在**不重放**的前提下继续（§10.3）。
- M2 不应假装拥有 M4 的能力。

## 候选方案

### 事务：A) 合并为 `commit` / B) 引入 `transaction()` 上下文管理器

- A 优点：调用点不易漏写事件；天然强制"状态变更必带事件"；`expected_version` 与事件在同一原子操作内校验。
- A 缺点：大批量只写事件（纯遥测）时不方便，需要一个独立的 `append_events`。
- B 优点：表达力强；缺点：容易嵌套误用，且协议实现方必须支持长期存活的事务对象。

### 恢复：A) 原地 resume（同一 `run_id`）/ B) 新建带 `parent_run_id` 的 run

- A 优点：`tool_call_id` 与 claim 记录天然连续，去重逻辑最简单。
- A 缺点：需要一个"该 run 是否仍有活进程"的判定手段，否则会和并发实例打架。
- B 优点：审计上"新一段运行"更清晰；缺点：`ConversationState` 需要维护 run 链，且 claim 记录要跨 run 关联。

## 决策

### 1. `Persistence` 接口收敛为

```python
class Persistence(Protocol):
    async def load(self, conversation_id: str) -> ConversationState | None: ...
    async def commit(
        self,
        state: ConversationState,
        expected_version: int,
        events: Sequence[RuntimeEvent],
    ) -> int: ...                       # 返回新 version
    async def append_events(self, events: Sequence[RuntimeEvent]) -> None: ...  # 仅遥测
    async def claim_tool_call(self, record: ToolCallRecord) -> ClaimResult: ...
    async def complete_tool_call(self, call_id: str, result: ToolResult) -> None: ...
```

- `commit` 必须在一个 SQLite 事务内完成：乐观版本校验 + 状态写入 + 事件追加。版本冲突抛 `VersionConflict`，不得覆盖。
- `commit` 成功返回 `version + 1` 或更高，调用方**必须**使用返回值更新内存状态，禁止自增假设。

### 2. 工具结果状态

`ToolResult.status` 扩展为：

```text
success | error | denied | cancelled | timeout | unknown_outcome
```

`unknown_outcome` 语义：调用已发出但结果不可知（进程在调用中途崩溃且无法探测）。它只能由恢复流程写入，**工具实现自身不得返回**。带此状态的记录在恢复时强制进入 `WAITING_APPROVAL`，禁止自动重放。

### 3. `RunStatus` 枚举与转换表

```text
CREATED        -> RUNNING | CANCELLED
RUNNING        -> WAITING_APPROVAL | COMPLETED | FAILED | CANCELLED
WAITING_APPROVAL -> RUNNING | CANCELLED | FAILED
COMPLETED | FAILED | CANCELLED -> (终态，不可重新进入 RUNNING)
```

非法转换抛 `InvalidStateTransition`。恢复流程不违反此表：崩溃时状态是 `RUNNING` 且进程已消失，恢复是 `RUNNING -> RUNNING` 的**重入**，由 `run.resumed` 事件标记，不算终态重进入。

### 4. 审批时序（D7）

- M2：审批为**进程内挂起**（`WAITING_APPROVAL` + CLI 交互确认）。进程退出即丢失，恢复不支持，此限制必须在 M2 文档与 CLI 帮助中显式声明。
- M4：审批记录落 SQLite，`Approval` 绑定 `run_id + tool_call_id + args_digest + scope`；参数摘要变化则批准失效。

### 5. 恢复归属：原地 resume（方案 A）+ run lease 心跳

> ⚠️ **本节已部分取代**：租约的键、TTL 与校验时机改由
> [ADR-0004](./0004-conversation-concurrency.md) §3–§5 规定——
> 键为 `conversation_id`（lineage root）而非 `run_id`，TTL 300s 且需续租，
> 并在每次 `commit()` 的事务内做 fencing（失去租约即拒写）。
> 下文保留原始决议，仅"原地 resume"这一结论继续有效。

- `run_lease(run_id, holder_id, heartbeat_at)` 表；持锁方定期心跳。
- 恢复条件：状态为 `RUNNING` 或 `WAITING_APPROVAL`，且 lease 心跳超过 `lease_ttl`（默认 30s）未更新。
- lease 仍新鲜时尝试 resume，必须报错退出（"另一进程仍在运行"），不得抢占。
- 状态为终态时不允许 resume；用户要续做请新建 run（`parent_run_id` 指向原 run），由后续里程碑在需要时引入。

## 后果

- 正面：状态与事件不可能脱节；`unknown_outcome` 有了类型归属；M2 不再假装能跨进程恢复；并发实例的安全由 lease 保证。
- 负面/风险：`commit` 粒度较粗，热路径上可能带来写放大（M1–M3 用内存实现时无影响）；lease 参数需按实际命令耗时调参，过短会误判可恢复。
- 迁移与回滚：M4 的 schema 从 v1 起步，尚无兼容负担；若后续引入事件溯源式存储，`commit` 语义可保留。

## 验证计划

- `tests/unit/test_state_machine.py`：非法转换逐个断言抛错；终态不可回 RUNNING。
- `tests/integration/test_sqlite_commit.py`：并发 `commit` 同版本时恰有一个成功；事件与状态在同一事务（注入中途失败后两者都不存在）。
- `tests/failure_injection/test_crash_recovery.py`：在 claim 后、执行中、执行后三个点杀进程，验证恢复行为分别为"可重试/转人工/不重放"。
- `tests/unit/test_claim.py`：重复 claim 返回既有状态，永不二次执行。
