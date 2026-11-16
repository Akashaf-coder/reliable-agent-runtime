# ADR-0004：会话并发模型与租约归属

- 状态：Accepted
- 日期：2026-11-11
- 决策者：项目维护者
- 关联工单：T4（M1 单进程守卫）、M2（审批与 steer 语义）、M4（持久化租约与 fencing）
- 关联章节：规范 §6.2、§6.4、§6.7、§10；ADR-0002 §1、§5
- 关系：**取代 ADR-0002 §5 中"租约键为 `run_id`、TTL 默认 30s"的规定**；ADR-0002 的其余决议继续有效。§2 的 `steer` 时间点被 ADR-0006 §8 修订

## 背景

T2 完成后梳理需求分解时发现一个未被定义的问题：**同一会话能否并发多个 run**。

当时的证据只有我们自己的 `ConversationState`——它只有一个 `run_id` 字段，说明"一会话一活跃 run"是隐含假设，但从未写进契约。ADR-0002 §5 曾把租约设计为：

```text
run_lease(run_id, holder_id, heartbeat_at)   # TTL 默认 30s
```

这个设计有三处问题，在阅读 NousResearch Hermes Agent 的公开实现后变得明确：

1. **键的层级错了**：Hermes 的租约键是 `conversation_id`（且解析到 lineage root），不是 session 或 run。
   原因是 transcript 会轮换——压缩、重置、分支都会产生新的物理 session id
   （旧会话 `end_reason='compression'`，新会话是它的 child）。若把锁挂在会变的 id 上，
   一次压缩就等于把锁丢了。
   依据：`hermes_state_common.py` 的 `session_turn_leases(conversation_id PK, holder, acquired_at, expires_at)`，
   以及 `_session_turn_lease_key_on_conn` 沿 lineage 回溯到根。
2. **只在开始时检查租约不够**：Hermes 在**每次追加消息的写事务内**校验 holder，
   不匹配即抛 `SessionTurnLeaseLostError` 拒绝写入（`_check_transcript_write_guards`）。
   这是 fencing token 模式：失去租约的旧写者不能"写到一半才发现自己已经出局"。
3. **TTL 30s 过短**：一次模型调用加工具执行经常超过 30 秒，会把"仍在运行的持有者"误判为可回收。
   Hermes 取 300s 并配合续租。

同时确认了并发需求的正解不是"并发写同一 transcript"，而是**并行用分支**：
Hermes 的分支先要求 `require_idle`（有 `queued/started/unknown` admission 或活租约则 `session_busy`），
再复制到边界消息生成新会话。Claude Code 侧公开文档同样以 `--fork-session` 表达"分叉而非并发"，
其公开 issue #73054 明确诉求是"让 `--fork-session` 对活会话安全"，反证当前也非并发写模型。

结论：**一个会话同一时刻只能有一个写者**，我们采用它，并修正 ADR-0002 的租约设计。

## 决策驱动因素

- 同一 transcript 上的两个写者会产生交错 flush，破坏"每条工具调用只有一条结果"等不变量。
- 锁的键必须比 transcript 更稳定，否则压缩/重置会丢锁。
- 崩溃恢复必须能判断"上一个持有者是死是活"，不能靠"最后一条消息看起来没写完"。
- M1–M3 没有 SQLite，不能为了这个约束提前引入持久化。

## 候选方案

### 方案 A：无租约，靠使用约定（Claude Code 风格）

- 优点：零实现成本。
- 缺点：崩溃后无法区分"进程死了"和"进程还在跑"，恢复算法只能猜；与规范 §10.3 冲突。

### 方案 B：仅进程内锁（`asyncio.Lock` per conversation）

- 优点：M1 立刻可用，无依赖。
- 缺点：跨进程无效；两个 CLI 同时 resume 同一会话时静默交错。

### 方案 C：持久化租约 + 事务内 fencing（Hermes 风格）

- 优点：跨进程有效；恢复有据可依；fencing 让旧写者无法污染 transcript。
- 缺点：每次写入多一次行校验；需要谨慎处理过期回收，否则会误抢。

## 决策

### 1. 粒度：一个 conversation 一个活跃 run

`conversation` 指**逻辑会话（lineage root）**，不是物理 transcript id。
一个 conversation 同时最多只有一个活跃 run；需要并行请在**不同 conversation** 中进行，
或（M5 之后）显式 fork 出一个带 `parent_conversation_id` 的子会话。

### 2. 第二个请求的语义：fail-closed

| 场景 | 行为 |
|---|---|
| M1–M3（单进程） | 立刻抛 `ConversationBusyError`，不排队、不静默降级 |
| M2（用户追加输入） | 用 `steer` 注入**当前** run（对应 Hermes 的 `busy_input_mode=steer`），不新开 run |
| 未来网关/多用户 | 才考虑 `queue`（排队等前一个 flush 完成） |

理由：CLI 单人场景下"排队"只会让用户困惑（它看起来像卡住），而 `steer` 才是用户真正想要的动作。

> ⚠️ **时间点修订**：`steer` 从 M2 推迟到 M3（见 [ADR-0006](./0006-approval-protocol.md) §8）。
> M2 仍为 fail-closed，M2 的工作量已包含审批、超时、重试与故障注入。

### 3. 租约表与身份

```sql
CREATE TABLE conversation_turn_lease (
    conversation_id TEXT PRIMARY KEY,   -- lineage root，不是 run_id / session_id
    holder          TEXT NOT NULL,      -- "<run_id>:<pid>:<nonce>"
    acquired_at     REAL NOT NULL,      -- epoch 秒
    expires_at      REAL NOT NULL
);
```

- TTL 默认 **300s**，持有者在 run 期间定期续租（建议每 TTL/3）。
- `holder` 必须包含 pid 与 nonce：pid 用于判定"持有者已死"，nonce 防止 pid 复用造成误判。
- 回收条件：`expires_at <= now` **或** holder 的 pid 已不存在。二者都不满足时不得抢占。

### 4. fencing：每次提交都验租约

`Persistence.commit()` 在同一事务内：

```text
BEGIN IMMEDIATE
  SELECT holder FROM conversation_turn_lease WHERE conversation_id=?
  IF holder != 当前 holder  -> ROLLBACK，抛 LeaseLostError
  校验 state.version == expected_version
  写入快照与事件
COMMIT
```

不允许"开始运行时检查一次、之后假定一直持有"。失去租约的 run 必须停止产生持久化副作用。

### 5. 恢复只能由"无活跃租约"触发

- 状态为 `RUNNING` / `WAITING_APPROVAL` 且租约过期或持有进程已死 → 允许 resume。
- resume 者必须**重新获取租约**（新 holder），并在事件流写入 `run.resumed`，注明被接管的旧 holder。
- 租约仍然有效时尝试 resume → 报"另一个进程仍在运行"，不得抢占。

### 6. 压缩与分支保持租约连续

- 压缩把物理 transcript 轮换到 child 会话时，租约键沿 lineage 解析到根，因此**不因轮换而失效**。
- 分支（M5）产生新的 conversation，租约随之独立；分支前要求源会话空闲，否则 `ConversationBusyError`。

### 7. M1–M3 的实现形态

接口先定、实现可换：

```python
class ConversationGuard(Protocol):
    async def acquire(self, conversation_id: str, holder: str) -> None: ...   # 拿不到抛 ConversationBusyError
    def assert_held(self, conversation_id: str, holder: str) -> None: ...     # fencing 检查点
    async def release(self, conversation_id: str, holder: str) -> None: ...
```

- M1–M3：`InMemoryConversationGuard`，内部 `dict[conversation_id, holder]` + `asyncio.Lock`，
  行为与目标态一致（第二请求 fail-closed）。
- M4：`SqliteConversationGuard`，实现上面的表与事务内 fencing，调用方无需改动。

## 后果

- 正面：并发语义从"隐含假设"变成可测试契约；压缩后不丢锁；崩溃恢复有客观依据；
  M1 就能用，不必等 M4。
- 负面/风险：
  - 单进程场景引入了一个额外对象（guard），若忘记在 CLI 层注入就形同虚设——T4 的测试必须覆盖"第二个 run 被拒"。
  - 租约回收依赖 pid 判活，跨机器不适用（本项目单机，已记录为限制）。
  - `steer` 在生产语义上要小心：注入的消息必须进入**同一 run 的事件流**，而不是伪装成新的 user 消息。
- 迁移与回滚：M1–M3 用内存实现，无持久化负担；若未来要多用户网关，把 guard 换成带 `queue` 语义的实现即可，
  `commit` 的 fencing 逻辑不变。

## 验证计划

| 层 | 测试 | 断言 |
|---|---|---|
| T4 单元 | 同一 conversation 并发两个 `run()` | 第二个抛 `ConversationBusyError`；第一个正常完成 |
| T4 单元 | 不同 conversation 并发 | 两者都能跑，互不阻塞 |
| T4 单元 | run 结束（成功/失败/取消）后 | 租约释放，下一个 run 可以获取 |
| M4 集成 | 两个进程同时 `acquire` | 恰有一个成功 |
| M4 集成 | 持有进程被 kill -9 | 租约在 TTL 内可被回收，且回收后能 resume |
| M4 集成 | 失去租约后调用 `commit` | 抛 `LeaseLostError`，数据库无新写入 |
| M4 集成 | 压缩轮换 transcript 后 | 租约仍由同一 holder 持有 |
| M4 集成 | lease 仍有效时的 resume | 被拒绝，提示另一个进程仍在运行 |

## 参考

- `NousResearch/hermes-agent`: `hermes_state_common.py`（`session_turn_leases` 表）、
  `hermes_state_compression.py`（`try_acquire_session_turn_lease` / `refresh_` / `release_`）、
  `hermes_state_messages.py`（`_check_transcript_write_guards` 的 fencing）、
  `hermes_state_mutation_guards.py`（`require_idle` → `session_busy`）、
  `gateway/turn_lease.py`（进程内 asyncio 租约及其已知边界）。
- `anthropics/claude-code` issue #73054：`--fork-session` 对活会话的安全性诉求、CLI 分支命令提案。
- 以上均为公开代码/公开 issue，仅作为设计参考，不构成行为兼容承诺。
