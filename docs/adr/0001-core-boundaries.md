# ADR-0001：核心边界、Protocol 归属与上下文对象

- 状态：Accepted
- 日期：2026-11-11
- 决策者：项目维护者
- 关联工单：T2、T4、T5
- 关联章节：规范 §4.2、§6.2、§6.3、§6.6、§12

## 背景

工程规范 v0.1 定义了 `ToolContext`、`PolicyContext` 两个类型，但只以字符串引用形式出现在 §6.3 与 §6.6，从未给出字段。同时 §12 的目录树把 `agent_loop.py`、`policy.py` 放在 `application/`，而 §6.2、§6.6 又把这些名字声明为 `Protocol`。

若不在实现前定死，会出现两个问题：

1. 工具与策略无法获得执行所需的上下文（工作区根、取消信号、超时），实现者只能各自塞参数，边界必然漂移；
2. Protocol 与其实现同名同目录，导致依赖方向被悄悄反转——`domain` 层可能反过来依赖 `application`。

## 决策驱动因素

- 依赖方向必须单向：`interfaces → application → domain`，`infrastructure` 只实现 `domain` 的 Protocol。
- 取消与超时必须能沿调用链传播，且不依赖全局变量（规范 §4.2 禁止全局单例）。
- 工具执行需要"配置快照"，否则工具行为会随运行中配置变化而漂移，破坏可重放性。

## 候选方案

### 方案 A：Protocol 留在 `domain`，实现在 `application`

- 优点：依赖方向天然正确；契约测试只依赖 `domain`；`application` 只写编排逻辑。
- 缺点：目录树比规范 §12 多一个 `domain/protocols.py`，需要回写规范（T9）。

### 方案 B：Protocol 与实现同处 `application`（照抄 §12 目录树）

- 优点：与规范目录树字面一致，少一次文档修改。
- 缺点：`domain` 无法声明契约，工具与 Provider 的实现将被迫 `import application`，分层名存实亡。

## 决策

采用方案 A。

1. `Protocol`（`ModelProvider`、`Tool`、`ToolRegistry`、`Policy`、`Persistence`、`Tracer`、`ContextEngine`、`AgentLoop`）与实体、错误、事件同处 `domain/`。
2. 实现类放 `application/`（`DefaultAgentLoop`、`DefaultContextEngine`、`RulePolicy`、`InMemoryToolRegistry`）或 `infrastructure/`（Provider、SQLite、文件系统、子进程）。
3. 实现类**不得**与 Protocol 同名，避免 `from ... import` 时的歧义。
4. 上下文对象按下列字段定稿（字段只增不减；增字段需新 ADR）：

```python
@dataclass(frozen=True)
class ToolContext:
    run_id: str
    conversation_id: str
    step: int
    tool_call_id: str
    workspace_root: Path          # 已 realpath 解析
    read_roots: tuple[Path, ...]
    write_roots: tuple[Path, ...]
    deadline_at: datetime | None  # 绝对时间，避免多层递减误差
    cancel_token: CancelToken     # asyncio.Event 的薄封装，只暴露 is_set/wait/raise_if_set
    event_sink: EventSink         # 只写事件，不能改状态
    artifact_store: ArtifactStore | None
    config: ToolRuntimeConfig     # 冻结的配置快照

@dataclass(frozen=True)
class PolicyContext:
    run_id: str
    step: int
    workspace_root: Path
    declared_risk: str
    declared_side_effect: str
    normalized_args: Mapping[str, Any]
    args_digest: str              # 审批绑定用，稳定序列化后的 sha256
    sandbox_available: bool
    grants: Sequence[Approval]    # 本 run 已有的人工批准
    prior_calls: Sequence[ToolCallRecord]
```

5. 所有上下文字段不可变；需要可变协作的（事件、artifact）通过显式对象传入，不走全局单例。

## 后果

- 正面：契约测试可只依赖 `domain`；工具与策略拿到完整执行上下文；取消传播路径唯一。
- 负面/风险：与规范 §12 目录树存在字面差异，T9 需回写；`ToolContext` 字段较多，实现时容易顺手塞入业务状态——评审时需检查"是否只有执行必需信息"。
- 迁移与回滚：阶段为 M1 且无外部消费者，回滚成本为零；若后续发现字段不足，按"只增不减"追加并记新 ADR。

## 验证计划

- `tests/unit/test_domain_protocols.py`：用 `runtime_checkable` 检查各实现满足 Protocol。
- 依赖方向检查：CI 中禁止 `domain/` 出现对 `application/`、`infrastructure/`、`interfaces/` 的 import（可用 ruff 的 `flake8-tidy-imports` 或简单 grep 断言）。
- `tests/unit/test_agent_loop.py`：取消令牌在工具执行中被观测到，且工具不读取任何全局状态。
