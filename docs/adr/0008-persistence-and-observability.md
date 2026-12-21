# ADR-0008：持久化、恢复与可观测性（M4）

- 状态：Accepted
- 日期：2026-12-16
- 决策者：项目维护者
- 关联工单：M4-T1…T8（见 `docs/plan.md` §4.3）
- 关联章节：规范 §6.4、§6.7、§6.8、§10、§14；ADR-0002（commit/状态机/unknown_outcome）、ADR-0004（租约与 fencing）、ADR-0005（终止原因）、ADR-0006（审批）、ADR-0007（compaction manifest）
- 关系：本 ADR 定 M4 的**数据库 schema、事务边界、claim/dedup、恢复算法与 tracing 口径**；不改变已接受的 ADR-0001…0007 决议

## 背景

M1–M3 的所有状态都在进程内存里：`ConversationState`、`RuntimeEvent`、`ToolCallRecord`、
`Approval`、`conversation_turn_lease`（仅内存版 `InMemoryConversationGuard`）以及
compaction manifest（只出现在 `context.compacted` 事件里）。进程退出后全部丢失。

ADR-0002 已定 `Persistence` 接口（`commit(state, expected_version, events)`、
`claim_tool_call`、`complete_tool_call`），ADR-0004 已定会话租约键是 `conversation_id`、
TTL 300s、`commit()` 事务内 fencing。但还缺五个具体决定：

1. **SQLite 实现细节**：用什么驱动、事务/并发模型、schema 与迁移；
2. **fencing 如何穿过接口**：`commit()` 没有 holder 参数，无法校验租约归属；
3. **loop 在哪些点 checkpoint、事件如何与状态原子提交**；
4. **崩溃后怎样重建未完成的工具调用**，特别是"有副作用的调用结果未知"；
5. **tracing / 脱敏 / CLI 查看器的范围**。

## 决策驱动因素

- M4 默认持久化是 SQLite（规范 §11.1），不新增非必要运行时依赖；
- 一条会话同一时刻只有一个活跃 run（ADR-0004）；所有状态写入都带乐观版本号；
- 副作用最多一次：claim 先于执行、结果先落库再续做；结果未知不得自动重放（§10.3）；
- 事件与状态不可脱节：同一个 `commit()` 事务；崩溃后以已提交 checkpoint 为准；
- 不破坏 M1–M3 的默认行为：`persistence=None` 时仍可纯内存运行；
- 本地单机范围：不做分布式锁/跨主机租约（超出 M4）。

## 决策

### 1. SQLite 驱动、连接与事务

- 使用 **Python 标准库 `sqlite3`**，所有数据库调用包在 `asyncio.to_thread` 中
  （不引入 `aiosqlite` 等新依赖）。
- 初始化：`PRAGMA journal_mode=WAL`、`PRAGMA foreign_keys=ON`、`busy_timeout=5000ms`;
  写操作一律 `BEGIN IMMEDIATE` 并在同一事务内完成校验与写入。
- **每次操作使用短连接**（打开→事务→关闭）。理由：避免一个连接跨 await 长期持有
  事务/锁，也让多进程访问天然走 SQLite 的锁与 WAL；M4 的性能不是目标。
- 数据库文件默认 `.runtime/state.db`（`.runtime/` 已在 `.gitignore`），通过
  `[persistence] path` 与 `RAR_PERSISTENCE_PATH` 配置；目录不存在时自动创建。
  **实现补充（M4-T6）**：增加 `[persistence] enabled`（默认 `false`）与
  `RAR_PERSISTENCE_ENABLED`，以保持 M1–M3 的纯内存路径与兼容性；启用后（或 CLI
  `rar ask --persist`、`rar resume`）才创建 SQLite 存储并把 guard 切换为 SQLite 租约。
- 内容为明文（会话消息需要可恢复），提醒用户保护该文件的权限与备份。

### 2. Schema v1 与迁移

```sql
CREATE TABLE schema_migrations (
    version    INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE conversation (
    conversation_id TEXT PRIMARY KEY,
    current_run_id  TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE run_state (
    run_id          TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversation(conversation_id) ON DELETE CASCADE,
    status          TEXT NOT NULL,
    step            INTEGER NOT NULL,
    pending_approval TEXT,
    summary         TEXT,
    facts_json      TEXT NOT NULL,
    version         INTEGER NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE message (
    id              TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversation(conversation_id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL,
    role            TEXT NOT NULL,
    content         TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    tool_call_id    TEXT,
    metadata_json   TEXT NOT NULL,
    UNIQUE (conversation_id, seq)
);

CREATE TABLE event (
    seq              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id         TEXT UNIQUE NOT NULL,
    conversation_id  TEXT,
    run_id           TEXT,
    event_type       TEXT NOT NULL,
    timestamp        TEXT NOT NULL,
    step_id          INTEGER,
    tool_call_id     TEXT,
    model_request_id TEXT,
    status           TEXT,
    duration_ms      INTEGER,
    error_code       TEXT,
    attributes_json  TEXT NOT NULL
);

CREATE TABLE tool_call (
    call_id     TEXT PRIMARY KEY,
    run_id      TEXT NOT NULL REFERENCES run_state(run_id) ON DELETE CASCADE,
    tool_name   TEXT NOT NULL,
    args_digest TEXT NOT NULL,
    state       TEXT NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    result_json TEXT
);

CREATE TABLE approval (
    approval_id  TEXT PRIMARY KEY,
    run_id       TEXT NOT NULL REFERENCES run_state(run_id) ON DELETE CASCADE,
    tool_call_id TEXT NOT NULL,
    args_digest  TEXT NOT NULL,
    scope        TEXT NOT NULL,
    granted_at   TEXT NOT NULL
);

CREATE TABLE conversation_turn_lease (
    conversation_id TEXT PRIMARY KEY,
    holder          TEXT NOT NULL,
    acquired_at     REAL NOT NULL,
    expires_at      REAL NOT NULL
);

CREATE INDEX idx_event_run ON event(run_id, seq);
CREATE INDEX idx_tool_call_run ON tool_call(run_id);
CREATE INDEX idx_approval_run ON approval(run_id);
```

约定：

- `schema_migrations` 记录已应用版本；迁移**只向前**，每个版本在单事务内执行。
  打开数据库时若已存版本高于已知最高版本 → 抛 `SchemaVersionError`（可诊断，不猜测加载）。
- `message` 按 `(conversation_id, seq)` 排序；`commit()` 用整表替换（DELETE + 重新 INSERT）
  当前会话消息，保证快照与 `state.messages` 一致；消息数在 M4 规模下很小。
- `conversation.current_run_id` 指向当前 run；`run_state.version` 是乐观锁版本。
- compaction 的 manifest 不单独建表：它就是 `context.compacted` 事件的 attributes。
- 审批记录只存**已批准**的 `Approval`（`approval` 表）；待审批/拒绝/超时由事件记录，
  重启后需要重新征求同意（拒绝/超时从未授予任何权限）。
- 备份说明：迁移前建议复制 `state.db`（含 `-wal`/`-shm` 时先停进程或使用 SQLite backup API）；
  写入 `docs/security.md`。

### 3. Persistence 协议 v0.5（fencing 显式化）

ADR-0004 要求 commit 事务内校验 holder，但原接口没有 holder 参数。修订为：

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

    async def append_events(self, events: Sequence["RuntimeEvent"]) -> None: ...  # 仅遥测

    async def lookup_claim(self, call_id: str) -> "ClaimResult | None": ...  # 只读，恢复分类用
    async def claim_tool_call(self, record: "ToolCallRecord", *, holder: str) -> "ClaimResult": ...
    async def complete_tool_call(self, call_id: str, result: "ToolResult", *, holder: str) -> None: ...
    async def reclaim_tool_call(self, call_id: str, *, holder: str) -> "ToolCallRecord": ...  # 仅只读工具恢复用

    async def record_approval(self, approval: "Approval", *, holder: str) -> None: ...
    async def list_approvals(self, run_id: str) -> Sequence["Approval"]: ...

    async def acquire_lease(self, conversation_id: str, holder: str, *, ttl_seconds: float = 300.0) -> None: ...
    async def renew_lease(self, conversation_id: str, holder: str, *, ttl_seconds: float = 300.0) -> None: ...
    async def release_lease(self, conversation_id: str, holder: str) -> None: ...
    async def lease_holder(self, conversation_id: str) -> str | None: ...
```

- `commit` / `claim_tool_call` / `complete_tool_call` / `reclaim_tool_call` 都在事务内校验
  `conversation_turn_lease` 的 holder 等于传入的 `holder` 且未过期；否则抛
  `LeaseLostError` 并**不写入**（fencing）。版本不等于 `expected_version` 时抛
  `VersionConflict`，不覆盖。
- `commit()` 在一个事务内：校验租约 → 校验乐观版本 → 写 `conversation`/`run_state`/`message`
  → 追加 `events` → 返回 `expected_version + 1`。调用方必须把返回值写回 `state.version`。
- `append_events()` 只用于不改变状态的遥测事件，不做版本校验；不得写入需要与状态一致的事件。
- `claim_tool_call` 语义（domain 新增 `ClaimResult` / `ClaimOutcome`）：

  | 既有状态 | `ClaimOutcome` | 调用方行为 |
  |---|---|---|
  | 无记录（新插入 `state=CLAIMED`） | `CLAIMED` | 可以执行工具 |
  | `CLAIMED` / `RUNNING` | `ALREADY_CLAIMED` | 不得再次执行 |
  | `SUCCEEDED`（带 `result_json`） | `ALREADY_SUCCEEDED` | 直接使用存储结果 |
  | `FAILED` / `CANCELLED`（带 `result_json`） | `ALREADY_FAILED` | 直接使用存储错误结果 |
  | `UNKNOWN_OUTCOME` | `UNKNOWN_OUTCOME` | 转人工，不执行 |

- `complete_tool_call` 把 `ToolResultStatus` 映射为 `ToolCallState` 并写入 `result_json`：
  `success→SUCCEEDED`，`error/denied/timeout→FAILED`，`cancelled→CANCELLED`，
  `unknown_outcome→UNKNOWN_OUTCOME`；只允许从 `CLAIMED`/`RUNNING` 转换，重复完成且结果不同
  抛 `PersistentStateError`（幂等相同结果则 no-op）。
- `reclaim_tool_call` 只用于"崩溃时处于 CLAIMED/RUNNING 且 `side_effect=none`"的工具：
  把状态重置为 `CLAIMED` 并 `attempts += 1`；调用方必须先确认工具无副作用。
  有副作用的调用**绝不调用它**。
- 新的领域错误（`domain/errors.py`）：`PersistenceError` 基类、`VersionConflict`、
  `SchemaVersionError`、`PersistentStateError`；已有 `LeaseLostError` 复用。

### 4. Loop 的 checkpoint 与事件提交

`DefaultAgentLoop` 增加可选的 `persistence: Persistence | None` 参数：

- `persistence=None` 时行为与 M1–M3 完全一致（纯内存）。
- 有 persistence 时，循环内部维护一个**事件缓冲**：`_emit()` 照常发给 `EventSink`
  （实时观察者）并追加到缓冲；**不直接写库**。checkpoint 时调用
  `persistence.commit(state, state.version, buffered_events, holder=holder)`，
  成功后把返回版本写回 `state.version` 并清空缓冲。
- checkpoint 点（对应规范 §10.1）：

  1. 运行开始（进入 RUNNING，写 `run.started`）之后；
  2. 每次模型调用**之前**（写 `model.requested`）与响应写回消息之后（写 `model.responded`）；
  3. 每次工具调用**之前**（写 `tool.proposed`）与结果写回消息之后（写 `tool.completed`）；
  4. 进入 `WAITING_APPROVAL`（写 `tool.approval_requested`）后、决定后（approved/denied 事件）；
  5. 终态（COMPLETED/LIMIT_REACHED/FAILED/CANCELLED）与对应事件。
- 工具执行采用 claim → 执行 → complete：
  - 执行前 `claim_tool_call(ToolCallRecord(...), holder)`；只有 `CLAIMED` 才执行；
    `ALREADY_SUCCEEDED`/`ALREADY_FAILED` 直接用 `result_json` 构造结果，不重复执行。
  - 执行后 `complete_tool_call(call_id, result, holder)`，再把 tool 消息追加到 state 并 checkpoint。
  - 审批批准后先 `record_approval(Approval, holder)`，再 claim/执行。
- **实现补充（M4-T5）**：`ToolRegistry` 协议新增只读 `preflight(call, ctx) -> PolicyResult | None`，
  只做策略判定、绝不执行工具（未知工具返回 None）。持久化循环用它在 claim 之前判断会否真正执行：
  `ALLOW` → claim → invoke；`REQUIRE_APPROVAL` → 审批 → `record_approval` → claim → invoke；
  `DENY`/未知工具 → 不创建 claim，由 `invoke` 返回精确拒绝结果。`invoke` 仍是唯一执行入口并会
  重新判定 Policy；`persistence=None` 保持原路径。
- 发生 `LeaseLostError` 时循环停止并向上抛出（**不得**把它当成普通工具失败继续执行）；
  内存中的未提交状态不是权威状态，恢复以最后一次 commit 为准。
- 事件顺序与非持久化路径保持一致（意图事件先于结果事件）。

### 5. 恢复算法

入口 `resume_conversation(persistence, conversation_id, ...)`（M4-T6 实现）：

1. `load(conversation_id)`；无记录 → 报错。终态（COMPLETED/LIMIT_REACHED/FAILED/CANCELLED）
   **不可 resume**（规范 §6.2）；CREATED 直接正常开始。
2. 租约：若现有 lease 未过期且 holder 进程仍存活 → 拒绝（`ConversationBusyError`，提示另一进程在运行）；
   否则接管（新 holder）并写 `run.resumed` 事件（attributes 记录被接管旧 holder）。
3. 读 `list_approvals(run_id)` 恢复该 run 已授予的 Approval 到上下文；
   未决审批在进程中丢失，重新进入审批流程（拒绝/超时从未授予权限，无需恢复）。
4. 从 `state.messages` 找出**未完成的 assistant 工具调用**（有 `tool_calls` 但无对应
   `role=tool` 结果），按 tool_call 表分类处理：

   | 情况 | 处理 |
   |---|---|
   | 无 claim 记录（工具从未开始） | 正常重新走 Policy/审批 → claim → 执行 |
   | claim 为 `SUCCEEDED`/`FAILED`/`CANCELLED` 且有 result | **不执行**，把已存储的结果补成 tool 消息 |
   | claim 为 `CLAIMED`/`RUNNING` 且工具 `side_effect=none` | 只读确定性工具可 `reclaim_tool_call` 后重新执行 |
   | claim 为 `CLAIMED`/`RUNNING` 且 `side_effect!=none` | **结果未知**：不执行，标记 `UNKNOWN_OUTCOME`，补一条说明可能已发生副作用的 tool 消息，状态转 `WAITING_APPROVAL`（`pending_approval` 记录该调用），写 `tool.unknown_outcome` 事件，停止恢复 |
   | claim 为 `UNKNOWN_OUTCOME` | 同上，保持人工处理，不重放 |

   有未知副作用时 `resume` 返回"需要人工处理"结果（不调用模型）；人工处理流程不在 M4 自动执行，
   在文档中说明（后续里程碑提供确认/补偿工具）。

5. 所有未完成调用处理完后，若状态为 `RUNNING`（或审批重新解决后），把 state 交回
   `DefaultAgentLoop.run()` 继续（循环从当前 step/messages 继续，先完成未决调用再请求模型）。

**实现补充（M4-T6）**：入口为 `application.resume.resume_conversation(persistence, conversation_id, *, loop, limits)`，
返回 `ResumeOutcome`（正常 `result`，或 `manual_intervention_required=true` 且 `result=None`）。
实际租约接管、`run.resumed` 事件与未决调用处理在 `DefaultAgentLoop.resume()` 内完成（单次租约生命周期）：
未决调用通过只读 `Persistence.lookup_claim(call_id)` 分类；结果未知时写 `tool.unknown_outcome` 事件、
以 `ToolResult(status=unknown_outcome)` 补 tool 消息、`state.wait_for_approval(call_id)`，并抛
`ManualInterventionRequired`；之后的状态保持 `WAITING_APPROVAL`，再次 resume 仍返回人工处理、不调用模型。
CLI：`rar ask --persist`（或配置启用）写入 SQLite；`rar resume <conversation_id>` 恢复，
人工处理场景退出码为 2。

### 6. Tracing、脱敏与查看器

- 事件已经结构化；M4 新增：
  - `RedactingEventSink` 或在持久化边界统一脱敏：字符串属性截断到上限（默认 500 字符），
    对疑似密钥（`sk-`、`Bearer`、`api_key`、`password`、`token` 等模式）替换为 `[REDACTED]`；
    不把消息内容、工具输出原文写进事件（原本就不写）。
  - CLI：`rar runs list`（最近 run 摘要）与 `rar runs show <conversation_or_run>`（按时间线显示
    步骤、模型/工具耗时、审批事件、compaction manifest、终止原因）；支持 `--json`。
  - 查看器只读已持久化的 `event`/`run_state`/`tool_call`/`approval` 表；不修改状态。
- 文档：`docs/security.md` 增加 SQLite 文件保护、备份/迁移说明、查看器脱敏口径。
- **实现补充（M4-T7）**：`domain.redaction.redact_event()` 递归脱敏 attributes（敏感 key：
  api_key/password/token/authorization 等；模式：sk-、ghp_、Bearer、key=value；默认截断 500 字符），
  `RedactingEventSink` 包装实时 sink，`SqlitePersistence` 在写入 event 表前再次脱敏；
  `AgentService` 默认把 events 包装为 `RedactingEventSink`。查看器 `application.run_viewer.RunViewer`
  只读查询并提供 `rar runs list` / `rar runs show <conversation_or_run>`（`--json`）。

### 7. 崩溃点故障注入（M4-T8 测试矩阵）

| 崩溃点 | 恢复期望 |
|---|---|
| 模型 intent 已提交、响应未回 | 恢复后重新调用模型；不会丢用户消息 |
| 模型响应已回、commit 前 | 恢复后以最后一次 commit 为准（重做该步）；无重复副作用 |
| 工具 claim 前 | 工具未执行，正常重新走策略/审批 |
| claim 已提交、工具执行前/中（无副作用工具） | `reclaim_tool_call` 后重试一次，结果正确 |
| claim 已提交、工具执行前/中（有副作用工具） | 标 `UNKNOWN_OUTCOME`、转 `WAITING_APPROVAL`，**绝不重放** |
| complete 已提交、tool 消息 commit 前 | 用存储结果补 tool 消息，不重复执行 |
| 审批通过后、claim 前 | 审批记录仍在，按既有结果继续；未决审批重新征求 |
| 压缩 commit 后 | `context.compacted` 事件与 manifest 可读，恢复后上下文可重建 |

## 后果

- 正面：状态/事件/claim/租约都在 SQLite 中原子持久化；崩溃可恢复且未知副作用不重放；
  协议与 schema 有明确版本；`persistence=None` 保持 M1–M3 用法；查看器不依赖外部服务。
- 负面/风险：
  - 每次操作短连接 + `commit()` 频繁调用，M4 性能不是目标；
  - SQLite 文件含明文会话内容，需要文件权限/备份管理；
  - 租约判活依赖本机 PID（`os.kill(pid, 0)`），跨主机/容器 PID 语义不适用（单机范围）；
  - 未知副作用只做"停下并标记"，没有自动补偿；
  - 迁移只向前，回滚需要备份（文档说明）。
- 迁移与回滚：新模块独立；`persistence=None` 可回退到内存路径；schema 版本不匹配显式拒绝。

## 验证计划

| 层 | 测试 | 断言 |
|---|---|---|
| 单元 | schema/迁移 | 新库应用迁移；版本号前进；打开更新版本拒绝（`SchemaVersionError`） |
| 单元 | commit 原子性 + 版本冲突 | 状态、消息、事件同时写入或一起回滚；旧版本 `VersionConflict` |
| 单元 | fencing | 非 holder/过期租约的 commit、claim、complete 被拒写 |
| 单元 | claim/dedup | 同 call_id 第二次 claim 返回既有状态，不生成第二次执行 |
| 单元 | complete 状态映射 | ToolResultStatus → ToolCallState，幂等/冲突规则 |
| 集成 | 租约 | TTL 过期/持有进程死亡可接管；有效租约拒绝抢占；续租 |
| 集成 | checkpoint | 每个 checkpoint 后数据库状态与事件顺序符合 §10.1 |
| 集成 | 恢复 | 各崩溃点矩阵；`UNKNOWN_OUTCOME` 不重放并转 `WAITING_APPROVAL` |
| CLI | `rar runs list/show` | 输出 run 摘要与时间线；`--json` 可解析；不泄漏触发脱敏的内容 |
| 安全回归 | 事件脱敏 | 密钥模式被替换、长字符串截断、原文不写入事件 |
