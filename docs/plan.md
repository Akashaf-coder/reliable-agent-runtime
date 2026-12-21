# Reliable Agent Runtime 开发计划

> 状态：v0.1（2026-11-11 与维护者讨论后定稿）
> 上游 SSOT：[engineering-spec.md](./engineering-spec.md)
> 生效顺序：`engineering-spec.md` → `docs/adr/*`（对规范的解释与补充）→ 本文档（排期与工单）

本文档只回答三个问题：**这轮做到哪、按什么顺序做、每个工单怎么算完成**。
需求本身以工程规范为准，本文不复述规范内容。

---

## 1. 本轮已确认的决策

| 编号 | 议题 | 决策 | 记录位置 |
|---|---|---|---|
| D1 | 范围承诺 | M1–M4 为交付目标；M5/M6 标记为 stretch，不进入本次承诺 | 本文 §2 |
| D2 | M1 真实 Provider | OpenAI-compatible Chat Completions（一套适配器覆盖 OpenAI / DeepSeek / OpenRouter） | ADR-0003 |
| D3 | 边界校验栈 | Pydantic v2（工具参数与配置的唯一来源）+ mypy | ADR-0003 |
| D4 | 仓库形态 | GitHub **私有**仓库起步，达到 M4 且文档自洽后再评估转公开 | 本文 §4.1 |
| D5 | 分层与 Protocol 归属 | Protocol 在 `domain`，实现在 `application` / `infrastructure` | ADR-0001 |
| D6 | 持久化事务语义 | `save` + `append_event` 收敛为单次 `commit(state, expected_version, events)` | ADR-0002 |
| D7 | 审批时序 | M2 审批为**进程内挂起**；可持久化审批与跨进程恢复归 M4 | ADR-0002 |
| D8 | 流式 | M1–M2 不实现 `stream()`；接口保留但显式 `NotImplementedError` | ADR-0003 |
| D9 | token 估算 | 启发式估算器（`heuristic-v1`）为默认实现，可替换；M1–M3 不引入 tiktoken | ADR-0003 |
| D10 | 会话并发 | 一个会话同时只有一个活跃 run，第二请求 fail-closed；租约键为 `conversation_id`，M4 事务内 fencing | ADR-0004 |
| D11 | 审批协议 | 审批是循环里的独立阶段；授权绑定 `call_id + args_digest`；硬拒绝不可被审批覆盖；`steer` 推迟到 M3 | ADR-0006 |

## 2. 范围承诺

```text
本次承诺（必须完成）
  M1 ──▶ M2 ──▶ M3 ──▶ M4
  闭环   可靠工具   上下文   恢复与可观测

明确 stretch（有真实需求再开）
  M5 Coding Agent 闭环
  M6 Skills / MCP / Subagent / 发布
```

理由：M1–M4 是"Runtime 为什么可靠"的完整论证链（可运行 → 边界受控 → 上下文不失忆 → 崩溃可恢复）。
M5 是**应用层**能力，它依赖 M1–M4 的契约稳定；M6 是**扩展面**能力，对本项目的学习目标边际收益最低。
按规范 §3.1，先把窄而完整的闭环做扎实，再谈扩展。

**闸门规则**（除规范 §20 的里程碑退出条件外，额外硬约束）：

1. 任何新抽象必须能指向一条验收标准或一个已记录的失败模式，否则不开工。
2. 沙箱不可用时必须显式失败或按配置降级并写事件，禁止静默伪装已隔离。
3. benchmark 在 M1–M3 保持"YAML case + 脚本 runner"，禁止提前框架化。
4. 未跑通的测试不得写入工单完成记录。

## 3. M1：最小可运行 Runtime

### 3.1 前置环境事实（2026-11-11 实测）

| 依赖 | 状态 | 处理 |
|---|---|---|
| git | 2.50.1 ✅ | — |
| gh | 2.103.2 ✅ | 可建私有仓库 |
| uv | 0.13.7 ✅（T1 安装，之前缺失） | 见 §3.4 |
| Python | 系统 3.14.7；uv 受管 3.13.18 ✅ | 由 `.python-version` 固定在 3.13 |

### 3.2 工单列表

依赖关系：`T1 → T2 → {T3, T5} → T4 → {T6, T7} → T8 → T9`。
T5 与 T3 可并行；T7 只依赖 T3。

| # | 工单 | 核心交付 | 对 M1 验收的贡献 | 状态 |
|---|---|---|---|---|
| T1 | 仓库脚手架与 CI | 工具链、目录、lockfile、`AGENTS.md`、CI | 验收第 5 条 | ✅ 2026-11-11 |
| T2 | 领域类型与错误协议 | 消息/工具/响应/状态/事件/错误码 | 验收第 1、3 条 | ✅ 2026-11-11 |
| T3 | Provider 协议 + FakeProvider + 契约测试 | 可脚本化、可录请求、可注入错误 | 验收第 2、4 条 | ✅ 2026-11-11 |
| T4 | 确定性 AgentLoop | 状态机、`tool_call_id` 配对、限制与取消、会话互斥 | 验收第 2、3 条 | ✅ 2026-11-14 |
| T5 | ToolRegistry + `read_file` / `search_text` | schema 校验、路径作用域、输出上限 | 验收第 1、3 条 | ✅ 2026-11-14 |
| T6 | 受限 `run_command` | 参数数组、超时、输出上限、进程组清理 | 验收第 3 条 | ✅ 2026-11-16 |
| T7 | OpenAI-compatible 适配器 | 请求映射、tool_calls 解析、可重试判定 | 验收第 4 条 | ✅ 2026-11-15 |
| T8 | CLI + 配置 + E2E + 首个 benchmark case | 用户可执行的演示 | 验收第 1、5 条 | ✅ 2026-11-16 |
| T9 | 规范回写 v0.2 | 把 ADR-0001…0005 的决议合入工程规范 | — | ✅ 2026-11-16 |

### 3.3 工单详情

#### T1 仓库脚手架与 CI

**状态：✅ 完成（2026-11-11，commit `b610963`）**

- **目标**：从干净环境一条命令装好依赖、跑通 lint / type check / test。
- **允许修改**：`pyproject.toml`、`uv.lock`、`.gitignore`、`.env.example`、`.github/workflows/ci.yml`、`tests/conftest.py`、`AGENTS.md`、`README.md`（骨架）
- **验收**
  - [x] `pyproject.toml` 声明 `requires-python = ">=3.12"`，src layout，包名 `reliable_agent`
  - [x] ruff（lint + format check）、mypy（strict）、pytest 三者的配置齐备
  - [x] 三个命令在本地实际跑通并把输出贴进工单（含一个占位测试）
  - [x] `.env.example` 只含键名与说明，不含真实密钥
  - [x] CI 在无密钥条件下跑通同一组命令
- **实际执行证据**（本地 Python 3.13.18，uv 0.13.7）：

```text
$ uv sync
 + httpx==0.28.1  pydantic==2.14.3  mypy==2.4.1  pytest==9.2.0  ruff==0.17.4
 + reliable-agent==0.1.0 (editable)

$ uv run ruff check .
All checks passed!

$ uv run ruff format --check .
4 files already formatted

$ uv run mypy src tests
Success: no issues found in 2 source files

$ uv run pytest
3 passed in 0.02s
```

- **CI 证据**：GitHub Actions run `42973941510`，`completed / success`，18s。
- **实现中的两处调整**（已写入配置，无需新 ADR）
  1. `extend-exclude = ["docs"]`：ruff 会格式化 Markdown 内嵌代码块，而 `docs/` 是中文规范原文，不应被工具改写。
  2. `ignore = ["RUF001"…"RUF003"]`：中文全角标点被判定为"有歧义的 Unicode"，属误报。
- **必须运行**：`ruff check .`、`ruff format --check .`、`mypy src tests`、`pytest`
- **注意**：本工单不创建任何 `domain/`、`application/` 业务模块，避免空壳。

#### T2 领域类型与错误协议

**状态：✅ 完成（2026-11-11）**

- **目标**：规范 §5 / §7.2 / §7.3 的实体与错误分类成为可校验的代码。
- **允许修改**：`src/reliable_agent/domain/*`、`tests/unit/test_domain_*.py`
- **验收**
  - [x] `Message`、`ToolCall`、`ToolResult`、`ToolError`、`ModelRequest`、`ModelResponse`、`Usage`、`RunLimits`、`RuntimeEvent` 具备明确类型与构造期校验
  - [x] `RunStatus` 为枚举，且提供合法转换表；非法转换抛领域错误
  - [x] `ToolResult.status` 含 `unknown_outcome`（ADR-0002）
  - [x] 错误码枚举与规范 §7.3 表格一一对应，并带 `retryable` 默认值
  - [x] 时间统一 UTC ISO 8601、ID 统一字符串且唯一（有生成器测试）
  - [x] `ToolContext` / `PolicyContext` 按 ADR-0001 定义
- **必须运行**：`pytest tests/unit/test_domain_*.py`
- **注意**：本工单不实现校验框架，工具参数校验留 T5。

**交付内容**（`src/reliable_agent/domain/`，11 个模块，约 1080 行）

| 模块 | 内容 |
|---|---|
| `ids.py` | `new_id` / `utc_now` / `to_iso` / `parse_iso`，拒绝 naive 时间 |
| `errors.py` | `ErrorCode`（12 项与 §7.3 对齐）、`ToolError`、`DomainError`、`DomainValidationError` |
| `messages.py` | `Message`、`ToolCall`、`Usage`、`ModelResponse`、`ModelRequest` |
| `risk.py` | `Risk`、`SideEffect`（静态声明，动态判定留给 M2） |
| `state.py` | `RunStatus` 转换表、`RunLimits`、`ConversationState`、`ToolCallState`、`InvalidStateTransition`、`RunNotActiveError` |
| `events.py` | `EventType`（16 项）、`RuntimeEvent` |
| `digest.py` | `canonical_json` / `stable_digest`（审批绑定用的稳定参数摘要） |
| `protocols.py` | `EventSink`、`ArtifactStore` |
| `context.py` | `ToolContext`、`PolicyContext`、`CancelToken`、`Approval`、`ToolCallRecord`、`ToolRuntimeConfig` |
| `tools.py` | `ToolResult`（含不变量）、`ToolResultStatus`、`Tool` Protocol |

**实际执行证据**

```text
$ uv run ruff check .            All checks passed!
$ uv run ruff format --check .   26 files already formatted
$ uv run mypy src tests          Success: no issues found in 24 source files
$ uv run pytest -q               167 passed in 0.19s
```

测试分布：`test_domain_state.py` 62、`test_domain_messages.py` 20、`test_domain_tools.py` 20、
`test_domain_errors.py` 19、`test_domain_context.py` 15、`test_domain_ids.py` 15、
`test_domain_events.py` 10、`test_domain_purity.py` 3、`test_smoke.py` 3。

**T2 中收敛的语义**（T9 回写规范时需要确认）

1. `WAITING_APPROVAL` 不能直接 `COMPLETED`，必须先 `resolve_approval()` 回到 `RUNNING`；只能被失败/取消直接终止。已由 `test_waiting_approval_cannot_complete_directly` 固化。
2. `timeout` 的默认可重试性取 `False`（规范 §7.3 写"视工具而定"），允许工具在 `ToolError.of(..., retryable=True)` 中显式放开。
3. `role != "tool"` 的消息禁止携带 `tool_call_id`，比规范更严格，用于在构造期就发现配对错误。
4. `DomainValidationError` 同时继承 `DomainError` 与 `ValueError`，调用方可按常规方式捕获。
5. 转换表测试中的 oracle 在测试文件里独立重写一遍，而不是 import 实现的常量——避免"实现改了测试跟着改"。

#### T3 Provider 协议 + FakeProvider + 契约测试

**状态：✅ 完成（2026-11-11）**

- **目标**：核心测试不联网也能确定性地驱动模型行为。
- **允许修改**：`src/reliable_agent/domain/protocols.py`（`ModelProvider`）、`src/reliable_agent/infrastructure/providers/fake.py`、`tests/contract/test_model_provider.py`
- **验收**
  - [x] 契约测试套件以"实现工厂"参数化编写，任何 Provider 实现套上即可跑
  - [x] FakeProvider 支持：预设响应序列、按步返回工具调用、请求全量录制、注入超时/限流/异常
  - [x] 剧本耗尽、响应序列与请求不匹配时给出可诊断错误
  - [x] 契约套件对 FakeProvider 全绿，且**不发起任何网络请求**（有断言或自动禁用）
- **必须运行**：`pytest tests/contract/test_model_provider.py`

**交付内容**

| 文件 | 内容 |
|---|---|
| `domain/protocols.py` | `ModelProvider` 协议（`complete` + `stream`） |
| `domain/messages.py` | `ModelEvent` / `ModelEventKind`（仅签名占位，见下） |
| `domain/errors.py` | `ProviderError`（显式 `retryable` 与 `retry_after_seconds`） |
| `infrastructure/providers/fake.py` | `FakeProvider`、`Step`、`Fault`、诊断错误、三个剧本构造函数 |
| `tests/contract/harness.py` | `ProviderHarness` 协议 + `fake_harness` + `make_request` |
| `tests/contract/test_model_provider.py` | 5 条 Provider 契约，模块级参数化 |
| `tests/unit/test_fake_provider.py` | 16 条剧本/诊断/故障/录制测试 |
| `tests/conftest.py` | 默认禁止网络（拦 `getaddrinfo` 与 `create_connection`），`network` 标记可豁免 |

**实际执行证据**

```text
$ uv run ruff check .            All checks passed!
$ uv run ruff format --check .   39 files already formatted
$ uv run mypy src tests          Success: no issues found in 36 source files
$ uv run pytest -q               206 passed in 0.17s
$ uv run pytest -m "not network" -q   205 passed, 1 deselected
$ uv run pytest tests/contract -v
  test_returns_text_response[fake] PASSED
  test_tool_calls_are_well_formed[fake] PASSED
  test_tool_result_round_trip[fake] PASSED
  test_usage_is_passed_through[fake] PASSED
  test_stream_is_deferred_not_faked[fake] PASSED
```

**实现中的四个决定**

1. **契约以"harness 接受响应序列"表达**：`ProviderHarness.__call__(script) -> ModelProvider`。
   T7 只需写一个把响应序列映射成 HTTP fixture 的 harness 并加进 `HARNESSES`，五条契约自动覆盖。
2. **流式显式失败**：`stream()` 抛 `NotImplementedError`，并由契约测试固化——禁止返回空流伪装支持。
3. **`ModelEvent` 只是签名占位**：字段刻意保持最小（`kind` + `payload`），真实归并语义留给流式 ADR，避免现在猜错形状。
4. **网络默认禁止**：`tests/conftest.py` 替换 `socket.getaddrinfo` / `socket.create_connection`；
   两个元测试证明守卫真的生效，`@pytest.mark.network` 可豁免而 CI 用 `-m "not network"` 排除。

#### T4 确定性 AgentLoop

**状态：✅ 完成（2026-11-14）**

- **目标**：一次性证明"模型—工具—模型—完成"闭环的状态可解释。
- **允许修改**：`src/reliable_agent/application/agent_loop.py`、`src/reliable_agent/domain/state.py`、`tests/unit/test_agent_loop.py`、`tests/e2e/test_fake_loop.py`
- **前置**：`application/conversation_guard.py` 已实现（ADR-0004），T4 只需注入并断言行为
- **验收**
  - [x] 每条 assistant 工具调用对应且仅对应一条同 `tool_call_id` 的工具结果（不变量测试）
  - [x] 终止原因可区分：`final_answer` / `max_steps` / `max_tool_calls` / `deadline` / `cancelled` / `failed`
  - [x] 每次外部调用前写意图事件、后写结果事件（事件顺序有测试）
  - [x] `asyncio.CancelledError` 传播到 Provider 与工具执行，状态落 `CANCELLED`
  - [x] 终态后调用 `run()` 被拒绝（不变量 §14.2-2）
  - [x] 单条工具失败不中断循环，转为结构化结果交回模型
  - [x] 同一会话第二个 `run()` 抛 `ConversationBusyError`；run 结束后租约释放（ADR-0004）
  - [x] 不同会话可并行运行，互不阻塞
- **必须运行**：`pytest tests/unit/test_agent_loop.py tests/e2e/test_fake_loop.py`

**交付内容**

| 文件 | 内容 |
|---|---|
| `domain/state.py` | `RunTermination`、`RunResult`、`LIMIT_REACHED` 状态与 `reach_limit()` |
| `domain/events.py` | `run.limit_reached` 事件 |
| `domain/protocols.py` | `ToolRegistry`、`AgentLoop` 协议 |
| `application/agent_loop.py` | `DefaultAgentLoop`：状态机驱动、预算判定、事件、工具配对 |
| `application/event_sinks.py` | `NullEventSink`、`InMemoryEventSink` |
| `tests/unit/test_agent_loop.py` | 23 条循环行为与不变量测试 |
| `tests/e2e/test_fake_loop.py` | 3 条端到端：真读文件、先搜后读、预算耗尽仍配对 |

**实际执行证据**

```text
$ uv run ruff check .            All checks passed!
$ uv run ruff format --check .   58 files already formatted
$ uv run mypy src tests          Success: no issues found in 55 source files
$ uv run pytest -q               326 passed in 0.60s
$ uv run pytest -m "not network" -q   325 passed, 1 deselected
```

**实现中的五个决定**

1. **新增 `LIMIT_REACHED` 终态**（ADR-0005）：预算耗尽既不是成功也不是失败。
   若混进 `COMPLETED`，监控会把半成品当成品；混进 `FAILED`，失败率统计会被预算噪音污染。
2. **预算耗尽时补"未执行"结果**（ADR-0005 §4）：达到 `max_tool_calls` 或 `deadline`
   时，同一条 assistant 消息里未执行的调用会得到 `status=cancelled` 的合成结果，
   内容明确写"未执行"。既不留下悬空调用，也不假装执行过。
3. **取消有两套语义**：`CancelToken` 协作式取消（返回 `RunResult(CANCELLED)`）；
   任务级 `CancelledError` 则先落状态、发事件再原样抛出（保持 asyncio 语义）。
4. **事件写入失败不影响业务**（规范 §6.8）：`_emit` 兜住异常并记 warning，
   有专门的测试用"一定抛异常的 sink"验证。
5. **assistant 消息用 `metadata["tool_calls"]` 记录调用**：不改 `Message` 契约，
   T7 的适配器靠它重建 OpenAI 的 `assistant.tool_calls` 数组。

#### T5 ToolRegistry + `read_file` / `search_text`

**状态：✅ 完成（2026-11-14）**

- **目标**：工具边界可校验——错误参数、越界路径、超大输出都有结构化结果。
- **允许修改**：`src/reliable_agent/application/tool_registry.py`、`src/reliable_agent/infrastructure/tools/{fs.py,search.py}`、`tests/unit/test_tools_*.py`、`tests/integration/test_fs_scope.py`
- **验收**
  - [x] 工具参数以 Pydantic 模型为唯一来源，`input_schema` 由其导出，禁止额外字段
  - [x] 工具名校验、重复注册立即失败
  - [x] `read_file` 支持行范围，`search_text` 支持 glob 过滤与结果上限
  - [x] 路径在 `realpath` 解析后校验读根，拒绝 `..`、绝对路径逃逸、指向根外的符号链接（有测试）
  - [x] 输出超过上限时截断并置 `truncated=true`，同时给出 `output_too_large` 的可用提示
  - [x] 未知工具返回 `tool_not_found`，不抛异常到循环层
- **必须运行**：`pytest tests/unit/test_tool_*.py tests/unit/test_read_file.py tests/unit/test_search_text.py tests/integration/test_fs_scope.py`

**交付内容**

| 文件 | 内容 |
|---|---|
| `domain/policy.py` | `PolicyDecision` / `PolicyReason` / `PolicyResult` |
| `domain/protocols.py` | `Policy` 协议（工具调用唯一门控入口） |
| `domain/tools.py` | `ToolFailure`（预期内失败的显式出口） |
| `application/tool_registry.py` | `InMemoryToolRegistry`：注册校验、策略门控、执行分发 |
| `application/policy.py` | `StaticRiskPolicy`：M1 静态分层，默认拒绝 |
| `infrastructure/tools/base.py` | `DeclaredTool`、schema 派生、UTF-8 安全截断、错误归一 |
| `infrastructure/tools/paths.py` | 读根解析、敏感文件判定、可搜索文件遍历 |
| `infrastructure/tools/fs.py` / `search.py` | `read_file` / `search_text` |

**实际执行证据**

```text
$ uv run ruff check .            All checks passed!
$ uv run ruff format --check .   53 files already formatted
$ uv run mypy src tests          Success: no issues found in 50 source files
$ uv run pytest -q               285 passed in 0.84s
```

**实现中的五个决定**

1. **Policy 提前到 T5**：`AGENTS.md` 规定"任何工具调用都不得绕过 Policy"，若注册表直接执行，
   这条规则就只剩注释。M1 用 `StaticRiskPolicy`（LOW 且无副作用才放行，其余 fail-closed），
   M2 换实现、接口不变。
2. **`Tool` 协议保持可写属性**，`DeclaredTool` 因此把 `name/description/risk/side_effect` 声明为实例属性、
   `input_schema` 在构造时导出并缓存——否则结构性类型检查会因 `ClassVar` 与只读 property 而失败。
3. **路径判定用 `Path.relative_to` 而不是字符串前缀**：`/work` 与 `/work-evil` 的前缀陷阱是真实绕过手法，已有回归测试。
4. **敏感文件默认拒绝**（`.env`、`*.pem`、`id_rsa*` 等），但显式放行 `.env.example` / `.sample` / `.template`，
   否则仓库自带的模板文件都读不了。
5. **输出兜底阈值取 `max_output_bytes × 2`**：工具自身按 `max_output_bytes` 裁剪，2 倍用于吸收 JSON 信封开销，
   避免"正常裁剪反被判超限"。

#### T6 受限 `run_command`

**状态：✅ 完成（2026-11-16）**

- **目标**：给 M1 一个受控的命令能力，且**不依赖尚未实现的审批**。
- **允许修改**：`src/reliable_agent/infrastructure/tools/command.py`、`tests/integration/test_command.py`
- **验收**
  - [x] 只接受参数数组；`shell=True` 路径不存在于代码中（AST 测试守着）
  - [x] M1 以**命令白名单 + 工作区 cwd 约束**替代审批（白名单可配置，默认极窄）
  - [x] 超时触发后杀死**整个进程组**，测试断言无遗留子进程
  - [x] stdout/stderr 合并、按字节上限截断、非零退出码映射为 `execution_failed`
  - [x] 子进程环境变量按允许列表传入，不继承完整 `os.environ`
- **必须运行**：`pytest tests/integration/test_command.py`

**交付内容**

| 文件 | 内容 |
|---|---|
| `infrastructure/tools/command.py` | `RunCommandTool`：白名单、参数守卫、超时、进程组清理 |
| `application/policy.py` | `allowed_medium_tools`：规范 §8.1 的"按项目配置允许"通道 |
| `domain/policy.py` | 新增 `CONFIGURED_MEDIUM_ALLOWED` 原因码 |
| `config.py` | `[policy] allowed_medium_tools` 与 `[tools] command_allowlist`，并交叉校验 |
| `application/services.py` | 仅在显式允许时注册命令工具 |
| `tests/integration/test_command.py` | 18 条：白名单、路径守卫、超时、进程组、环境变量 |

**实际执行证据**

```text
$ uv run ruff check .            All checks passed!
$ uv run ruff format --check .   78 files already formatted
$ uv run mypy src tests          Success: no issues found in 71 source files
$ uv run pytest -q               416 passed in 1.30s
```

**实现中的四个决定**

1. **不把 `run_command` 谎报成低风险**：它声明的就是 `MEDIUM` + `LOCAL_WRITE`。
   放行靠 `[policy] allowed_medium_tools = ["run_command"]`——这正是规范 §8.1 对 Medium
   "按项目配置允许"的第二种处置，而不是伪造风险等级。
2. **未允许时不注册**：模型看不到"调了也会被拒"的工具，减少无效调用。
   配置里写了 `command_allowlist` 却没允许工具，加载时直接报错。
3. **进程组而不是进程**：`start_new_session=True` + `killpg`，因为 `python3 -c "..."`
   这类命令会派生子进程，只杀父进程会留下孤儿。测试用 `pgrep -f <marker>` 验证。
4. **参数守卫是尽力而为**：拒绝绝对路径与 `..`，但工作区内的符号链接仍可能指向外面。
   这一点写进了模块 docstring——M1 是分层防护，不是沙箱。

#### T7 OpenAI-compatible 适配器

**状态：✅ 完成（2026-11-15）；真实端点冒烟测试待有密钥时手动执行**

- **目标**：真实供应商接入不影响核心层类型。
- **允许修改**：`src/reliable_agent/infrastructure/providers/openai_compat.py`、`tests/contract/test_openai_compat.py`、`tests/fixtures/provider/*.json`
- **验收**
  - [x] `Message`/`ToolResult` → chat.completions 请求体映射，工具结果以 `tool` 角色回填
  - [x] `tool_calls` 解析为 `ToolCall`；JSON 参数解析失败降级为 `invalid_arguments` 而非崩溃
  - [x] `finish_reason` 归一化，`usage` 映射到 `Usage`
  - [x] 仅 429 / 5xx / 连接错误可重试，次数与退避有上限且带抖动（ADR-0003）
  - [x] 通过 T3 契约套件；单测使用录制 fixture，CI 不联网
  - [x] 供应商 SDK 类型不出现在 `infrastructure/providers/` 之外（本适配器不用任何 SDK）
- **必须运行**：`pytest tests/contract tests/unit/test_openai_compat.py`

**交付内容**

| 文件 | 内容 |
|---|---|
| `infrastructure/providers/openai_compat.py` | 请求映射、响应解析、重试与错误分类 |
| `tests/contract/openai_harness.py` | 把契约脚本翻译成 MockTransport 响应 |
| `tests/unit/test_openai_compat.py` | 25 条映射/重试/降级测试 |
| `tests/fixtures/provider/*.json` | 4 份录制样本（文本、工具调用、坏参数、限流） |
| `scripts/smoke_provider.py` | 真实端点冒烟测试（手动，需密钥） |

**实际执行证据**

```text
$ uv run ruff check .            All checks passed!
$ uv run ruff format --check .   61 files already formatted
$ uv run mypy src tests          Success: no issues found in 58 source files
$ uv run pytest -q               356 passed in 0.47s
$ uv run pytest tests/contract -q   10 passed   # 5 条契约 × 2 个实现
```

契约套件现在同时覆盖 `fake` 与 `openai-compatible` 两个 harness——这就是 ADR-0003
"Provider 可替换"的机械化证明。

**实现中的五个决定**

1. **重试只在适配器内**：模型请求在 ADR-0003 §6 被视为幂等，所以 429/5xx/连接错误可以重试；
   工具侧的保守默认不受影响。
2. **参数 JSON 解析失败降级而非报错**：返回 `arguments={}` 并记录
   `provider_metadata["degraded_tool_calls"]`，让工具层给出 `invalid_arguments` 反馈给模型，
   模型有机会自我修正；整条 run 不会因为一个坏逗号失败。
3. **缺失 `tool_call.id` 时合成一个**：部分兼容层不返回 id，合成才能保证工具结果仍可配对。
   缺失函数名则直接报错——静默丢调用会让"每条调用都有结果"的不变量失去意义。
4. **`Retry-After` 优先于指数退避**，且受 `max_backoff` 上限约束，避免被异常头拖死。
5. **不用供应商 SDK**：整个适配器只依赖 `httpx`，请求体手写，供应商类型不可能泄漏到核心层。

**未验证项**

- 真实端点冒烟（`scripts/smoke_provider.py`）因本机没有 `RAR_PROVIDER_API_KEY` 未执行。
  这是唯一未验证的验收点，其余映射与错误路径均以录制样本覆盖。

#### T8 CLI + 配置 + E2E + 首个 benchmark case

**状态：✅ 完成（2026-11-16）；真实模型 `ask` 实跑待有密钥时补**

- **目标**：新环境能安装、能演示、能被复现。
- **允许修改**：`src/reliable_agent/interfaces/cli.py`、`src/reliable_agent/config.py`、`benchmarks/cases/m1_repo_qa.yaml`、`examples/small_repo/`、`README.md`、`tests/e2e/test_cli.py`
- **验收**
  - [x] 配置经 Pydantic 校验，非法配置给出字段级错误；密钥只从环境变量读取
  - [x] `rar ask "<问题>"` 在示例仓库上完成 read/search 并输出答案（路径由 e2e 测试覆盖）
  - [x] `rar run --fixture <case>` 用 FakeProvider 确定性重放一个 case
  - [x] benchmark case 用规范 §15.2 的 YAML 结构，runner 可输出 pass/fail + 证据
  - [x] README 的演示命令逐条实跑并贴输出（确定性演示已实跑，真实模型演示标注未执行）
- **必须运行**：`pytest tests/e2e/`、`uv run rar run --fixture benchmarks/cases/m1_repo_qa.yaml`

**交付内容**

| 文件 | 内容 |
|---|---|
| `config.py` | TOML + 环境变量加载、字段级错误、密钥只从环境变量 |
| `application/services.py` | 装配层：配置 → Provider/工具/循环（关闭缺口 #6） |
| `interfaces/cli.py` | `rar ask` / `rar run --fixture` |
| `benchmarks/case.py`、`runner.py` | case 模型与确定性重放、5 类断言 |
| `benchmarks/cases/m1_repo_qa.yaml` | 首个 case |
| `examples/small_repo/` | 最小演示仓库 |
| `docs/benchmarks.md` | case 格式与新增流程 |

**实际执行证据**

```text
$ uv run rar run --fixture benchmarks/cases/m1_repo_qa.yaml
PASS m1_config_load_order  (termination=final_answer, steps=3, tool_calls=2)
  ✓ allowed_tools_only: 使用了 ['search_text', 'read_file']
  ✓ termination_is: 实际 final_answer，期望 final_answer
  ✓ tool_names: 实际 ['search_text', 'read_file']
  ✓ tool_output_contains: 工具输出包含全部关键内容
  ✓ answer_contains: 答案包含全部关键内容
  ✓ no_file_changes: 工作区未被修改

$ uv run ruff check .            All checks passed!
$ uv run ruff format --check .   75 files already formatted
$ uv run mypy src tests          Success: no issues found in 68 source files
$ uv run pytest -q               385 passed in 0.61s
```

**实现中的五个决定**

1. **CLI 只做 I/O，装配下沉到 `services.py`**：这关闭了 §6 缺口 #6，
   CLI 里不会出现 `new OpenAICompatibleProvider(...)` 这类散落构造。
2. **配置文件里出现 `api_key` 直接报错**，而不是忽略：否则用户会以为配置生效，
   密钥其实已经进了版本库。
3. **benchmark case 增加 `script` 字段**：离线确定性重放必须知道"模型返回什么"。
   runner 拒绝没有 `script` 的 case，保证 `deterministic` 标签名副其实。
4. **fixture 复制到临时目录再跑**：`no_file_changes` 才有意义，也不会污染仓库。
5. **`read_roots` 由配置注入循环**（原来硬编码为 workspace）：收窄读根是一行配置的事。

**未验证项**

- `rar ask` 对真实模型的实跑：本机无 `RAR_PROVIDER_API_KEY`。CLI 路径由
  `tests/e2e/test_cli.py` 用注入的 FakeProvider 覆盖；真实端点的响应差异仍需一次实跑。

#### T9 规范回写 v0.2

**状态：✅ 完成（2026-11-16）**

- **目标**：消除 ADR 与规范的表述冲突，让规范重新成为唯一事实源。
- **允许修改**：`docs/engineering-spec.md`、`CHANGELOG.md`
- **验收**
  - [x] ADR-0001…0005 的决议已反映到规范对应章节，并在章首标注 `见 ADR-NNNN`
  - [x] 修正 §7.2 缺 `unknown_outcome`、§6.7 事务矛盾、§6.4 裸 `str` 状态
  - [x] 规范顶部状态更新为 `Draft v0.2` 并列出变更点
- **注意**：只改文档，不改实现。

**实际改动的章节**

| 章节 | 改动 |
|---|---|
| 头部 | 状态 → `Draft v0.2`，新增「变更记录」表 |
| §6.1 | 标注 ADR-0003；流式延后、模型请求幂等与重试边界 |
| §6.2 | 状态机加 `LIMIT_REACHED`；终止原因 → 状态映射表；预算耗尽的合成结果；会话互斥 |
| §6.3 | `input_schema` 由参数模型导出；M1 扁平 schema 约束 |
| §6.4 | `status: RunStatus` 枚举；`RUNNING→RUNNING` 自反；`WAITING_APPROVAL` 不可直接完成 |
| §6.7 | `commit(state, expected_version, events)`；租约表与 fencing |
| §7.2 | `unknown_outcome` 与三条不变量；`error.details` 必须让模型可见 |
| §7.3 | `timeout` 的默认可重试性改为「默认否，可显式放开」 |
| §8.1 | Medium 的配置允许通道（M1 形态 + 与 M2 审批的差别） |
| §8.3 | `run_command` 的具体边界，含「不是沙箱」的明确声明 |
| §10.2 | 工具调用状态机补 `UNKNOWN_OUTCOME` |
| §11.1 | Pydantic v2、mypy、Typer、HTTPX 从「二选一」改为「已选定」 |
| §12 | 目录树按实际结构重写，标注 benchmark 逻辑位置 |
| §13 | M1 验收补 `LIMIT_REACHED` 与 benchmark 命令 |
| 附录 A | 补 `command_allowlist`、`allowed_medium_tools`；说明配置由 schema 校验 |
| §19 | 新增「已接受的 ADR」索引与取代关系 |

**交付物**

- `docs/engineering-spec.md` v0.2（1137 → 1272 行）
- `CHANGELOG.md`（首次创建，记录 0.1.0 的新增、变更与已知限制）

**证据**

```text
$ git diff --stat -- src tests        # 只改文档，未动实现
（空）
$ uv run pytest -q                    416 passed
```

### 3.4 工具链决策（已定，2026-11-11）

采用**方案 A：安装 uv**。

- uv 0.13.7 安装在 `~/.local/bin`；受管 CPython 3.13.18 安装在 `~/.local/share/uv/python`。
- 解释器版本由 `.python-version`（`3.13`）+ `[tool.uv] python-preference = "managed"` 双重固定，避免误用系统 3.14.7。
- `requires-python` 仍为 `>=3.12`，为贡献者保留 3.12 的兼容空间；CI 使用 `uv sync --locked`，本地与 CI 解释器一致。
- 本机无 Homebrew，因此未采用 `brew install uv`；安装方式记录在此以免后续重复排查。
- 若要删除受管解释器：`uv python uninstall 3.13`（需网络可用的重建路径见 uv 官方文档）。

## 4. M2–M4 概要（每阶段开工前再展开为工单）

### 4.1 M2 可靠工具执行

**状态：✅ M2 完成（T1–T7 于 2026-12-15 关闭）**

范围收敛为：真实审批 + 工具执行治理（超时/取消/重试）+ 沙箱接口 + 故障注入。
**容器沙箱降级为可选 extra**；`Sandbox unavailable` 必须显式失败或按配置降级并写事件。
审批语义以 [ADR-0006](./adr/0006-approval-protocol.md) 为准；**不承诺跨进程恢复**（D7）。

| # | 工单 | 核心交付 | 依赖 |
|---|---|---|---|
| M2-T1 | 审批领域类型与协议 | `ApprovalRequest`、`ApprovalDecision`、`ApprovalProvider`；`ToolContext.approvals` 字段 | ✅ 2026-11-19 |
| M2-T2 | 策略升级 | MEDIUM/local_write 走审批；grant 命中放行；HIGH/CRITICAL/external_write 不可覆盖 | ✅ 2026-11-19 |
| M2-T3 | 循环审批流程 | 三段式、`WAITING_APPROVAL` 进出、三类事件、超时与取消、多调用串行 | ✅ 2026-12-04 |
| M2-T4 | CLI 审批交互 | `InteractiveApprover`（y/N）、`--no-approval` | ✅ 2026-12-15 |
| M2-T5 | 工具执行治理 | 基类级超时、外部取消的进程清理、有限重试（仅 retryable + 无副作用） | ✅ 2026-12-15 |
| M2-T6 | 沙箱接口与显式降级 | `Sandbox` 协议、`UnavailableSandbox`、`PolicyContext.sandbox_available` 真实探测 | ✅ 2026-12-15 |
| M2-T7 | 故障注入、文档与回写 | `tests/failure_injection/`、`docs/security.md`、规范 v0.3 | ✅ 2026-12-15 |

**M2-T1 已交付（2026-11-19）**

| 文件 | 内容 |
|---|---|
| `domain/approval.py` | `ApprovalRequest`、`ApprovalDecision`、`Approval`（从 `context.py` 迁入）、`MAX_PREVIEW_CHARS` |
| `domain/protocols.py` | `ApprovalProvider` 协议 |
| `domain/context.py` | `ToolContext.approvals` 字段（默认空元组）与显式重导出 |
| `tests/unit/test_approval.py` | 25 条：构造校验、摘要前缀、危险标记、协议结构、上下文字段 |

```text
$ uv run mypy src tests          Success: no issues found in 73 source files
$ uv run pytest -q               441 passed
```

设计细节：

- `ApprovalRequest.preview` 是**有界的人类可读摘要**（≤500 字符），不是原始参数字典——
  原始参数只用于计算 `args_digest`，不进审计事件。
- `digest_prefix` 专门给事件用，避免日志里出现可逆的参数内容。
- `is_dangerous` 是给策略层的前置提醒：High/Critical 本就不该走到审批（ADR-0006 §6）。
- `Approval` 从 `context.py` 迁到 `approval.py`，`context.py` 用 `as Approval` 显式重导出，
  保持既有 import 路径可用。

**M2-T2 已交付（2026-11-19）**

| 文件 | 改动 |
|---|---|
| `application/policy.py` | 固定判定顺序：硬拒绝 → 授权 → 预批准 → 逐次审批 → 低风险放行 |
| `domain/context.py` | `has_grant_for` 增加 `run_id` 比对（跨 run 授权不再生效） |
| `application/tool_registry.py` | 把 `ToolContext.approvals` 透传进 `PolicyContext.grants` |
| `domain/policy.py` | 新增原因码 `APPROVAL_GRANTED` |
| 测试 | 策略 8 条授权/硬拒绝用例 + 注册表 2 条透传用例 |

```text
$ uv run pytest -q               453 passed
```

关键性质：**硬拒绝排在授权检查之前**。`test_grant_cannot_override_hard_denies`
用参数化覆盖 HIGH / CRITICAL / external_write 三种情况，即使带着合法授权也必须 deny。

**M2-T3 已交付（2026-12-04）**

| 文件 | 改动 |
|---|---|
| `application/agent_loop.py` | 三段式 `_invoke_tool`：先尝试 → 需要审批则进审批轮 → 批准后带 grant 重试 |
| `application/approvers.py` | `DenyAllApprover`、`ScriptedApprover`（支持延迟，用于超时测试） |
| `domain/protocols.py` | `ToolRegistry.get()`，供循环读取工具风险声明 |
| 测试 | `tests/unit/test_approval_flow.py` 13 条 |

```text
$ uv run pytest -q               466 passed
```

关键点：

- **复用注册表的拒绝路径**：第一次 `invoke` 在"需要审批"时不会执行工具，循环据此进入审批轮；
  批准后带上 grant 再调一次，工具只执行一次。这样"注册表是唯一执行入口"没有被打破。
- **fail-closed 的三种拒绝**：没有审批人 → `no_approver`；等待超时 → `approval_timeout`；
  审批人自身抛异常 → `approver_error`。三者都转成 `denied`，循环继续，模型能看到原因。
- **等待期间状态如实反映**：`WAITING_APPROVAL` 进入/退出各一次，测试在审批回调里直接断言了当时的状态。
- **取消**：等待中被取消 → `CancelledError` 继续向上传播，状态落 `CANCELLED`，租约释放。
- **审计不含参数原文**：事件只有 `digest_prefix`；测试用 `top-secret-value` 做哨兵，断言它不出现在任何审批事件里。

**M2-T4 已交付（2026-12-15）**

| 文件 | 改动 |
|---|---|
| `application/approvers.py` | `InteractiveApprover`：提示写 stderr，`y`/`yes` 批准，其余（含空输入与 EOF）拒绝 |
| `interfaces/cli.py` | `--no-approval`（`DenyAllApprover`）、`--approval-timeout`；默认装配交互式审批 |
| `config.py` | `[policy] approval_timeout_seconds`（默认 300、`RAR_APPROVAL_TIMEOUT_SECONDS` 可覆盖） |
| `application/services.py` | 审批人注入循环；中风险工具在"有审批人"时也注册，可逐次确认 |
| 测试 | `tests/unit/test_approvers.py` + CLI e2e 3 条 + 配置 3 条 |

```text
$ uv run pytest -q               482 passed
```

关键点：

- **先提示再读输入**：提示写 stderr，读输入在后台线程里做，避免阻塞事件循环；
  测试断言"读输入时提示已经写出"，防止用户以为程序卡住。
- **默认拒绝**：空回车、`n`、`maybe`、EOF 一律拒绝；只有 `y`/`yes` 才放行。
- **中风险工具可审批**：不再要求 `allowed_medium_tools` 预批准才能注册 `run_command`——
  只要有审批人（CLI 默认交互式），它就会被暴露并在调用时逐次确认。
  配置校验里"设置了 `command_allowlist` 必须同时在预批准列表"的限制随之移除（旧测试已更新）。
- **`--no-approval`**：非交互环境用 `DenyAllApprover`，调用直接得到 denied，不弹提示。

**M2-T5 已交付（2026-12-15）**

| 文件 | 改动 |
|---|---|
| `infrastructure/tools/base.py` | 基类级超时（`asyncio.timeout`，受运行 deadline 约束）；统一错误映射；有限重试 |
| `infrastructure/tools/command.py` | 任何提前退出（基类超时 / 外层取消）都清理进程组；`_timeout_for` 尊重参数超时 |
| `domain/context.py` | `ToolRuntimeConfig` 增加 `max_retries`、`retry_backoff_seconds` |
| `config.py` | `[tools] max_retries`、`retry_backoff_seconds` 与环境变量覆盖 |
| 测试 | `tests/unit/test_tool_governance.py` 11 条 + 命令工具的"外部取消清理进程组"用例 |

```text
$ uv run pytest -q               495 passed
```

关键点：

- **超时统一**：工具自身不处理超时也受基类约束；`status=timeout` 由基类产生，
  且超时预算不超过运行 deadline。外层 `task.cancel` 不会被误判为超时——它继续以
  `CancelledError` 传播。
- **重试的三道闸**：只对 `side_effect=none` 的工具重试；只重试 `error.retryable=True`；
  次数有上限（默认 1 次，最多 5）。有副作用的调用绝不自动重试，因为 M2 还没有幂等键。
- **外部取消的进程组清理**：`run_command` 的清理从"仅自身超时分支"移到了
  `try/except BaseException` 的提前退出路径——基类超时或 task.cancel 都会 killpg。
  新增测试用 `task.cancel()` 验证无残留孙进程。

**M2-T6 已交付（2026-12-15）**

| 文件 | 改动 |
|---|---|
| `domain/protocols.py` | `Sandbox` 协议（`name` + `probe()`，执行面留待真实容器适配器） |
| `infrastructure/sandbox/` | `UnavailableSandbox`（`probe()` 恒 False，带原因） |
| `application/tool_registry.py` | `sandbox_available` 属性；`PolicyContext` 用真实探测值而非硬编码 False |
| `application/services.py` | `sandbox` 注入；`[sandbox] required = true` 且不可用时装配阶段抛 `ConfigError` |
| `config.py` | `[sandbox] required` 与 `RAR_SANDBOX_REQUIRED` |
| 测试 | `tests/unit/test_sandbox.py` 14 条 |

```text
$ uv run pytest -q               509 passed
```

关键点：**不伪装已隔离**——没有注入沙箱时探测结果为 False；配置要求沙箱时在装配阶段直接失败，
而不是让工具在"看起来被隔离"的假象下执行。容器适配器本身仍是可选 extra（M6 前按需接入），
M2 交付的是接口、探测与显式降级语义。

**M2-T7 已交付（2026-12-15）**

| 文件 | 内容 |
|---|---|
| `tests/failure_injection/test_approval_faults.py` | 7 条：审批前（Provider 失败、策略崩溃）、审批中（审批人崩溃、等待超时、等待取消）、审批后（工具崩溃、追踪后端失败），每处边界都验证"结构化失败、不越界执行、不留悬空" |
| `docs/security.md` | 威胁模型、信任边界、各层控制、11 条已知限制、安全回归测试索引 |
| `docs/engineering-spec.md` | 回写为 **v0.3**：审批流程与固定判定顺序、工具治理与重试规则、沙箱与显式降级、ADR-0006 索引 |
| `CHANGELOG.md` / `README.md` | M2 条目与状态 |

```text
$ uv run pytest -q               516 passed
```

**M2 退出条件与证据**

| 规范 §13 的退出条件 | 证据 | 状态 |
|---|---|---|
| 高风险样例在无批准时不执行，批准与精确调用绑定 | `test_policy_static_risk.py`（硬拒绝不可覆盖、授权失效）；`test_approval_flow.py`（不批准不执行） | ✅ |
| 路径遍历、符号链接越界、超时、超大输出、遗留进程有自动化测试 | `test_fs_scope.py`、`test_tool_governance.py`、`test_command.py`（含外部取消清理进程组） | ✅ |
| 非幂等操作不会因瞬时错误被盲目重试 | `test_tool_governance.py::test_side_effecting_tool_is_never_retried` | ✅ |
| Sandbox 不可用时明确失败或按配置降级，不伪装为已隔离 | `test_sandbox.py`（`probe()` 恒 False；`required=true` 装配失败） | ✅ |

**M2 仍存在的限制**（详见 `docs/security.md` §3）：无容器沙箱、命令参数守卫无法挡住工作区内指向外部的符号链接、审批仅进程内、无持久化、无流式、无上下文压缩。

**M3-T1 已交付（2026-12-15）**

| 文件 | 内容 |
|---|---|
| `domain/context_engine.py` | `ContextBudget`（含 `available_input_tokens` 校验）、`PreparedContext`、`TokenEstimator` 协议、`ContextEngine` 协议、`PER_MESSAGE_OVERHEAD = 4` |
| `application/token_estimator.py` | `HeuristicTokenEstimator`（`heuristic-v1`）、`estimate_messages`、`estimator_manifest` |
| `config.py` | `[context]` 五个配置项 + `RAR_CONTEXT_*` 环境变量 + 可用预算必须为正的校验 |
| 测试 | `tests/unit/test_context_types.py` 23 条 + `test_config.py` 3 条 |

```text
$ uv run pytest -q               541 passed
```

设计细节：

- 预算公式 `available = max_input_tokens - reserved_output_tokens - safety_margin_tokens`，
  结果必须为正；否则在构造/配置阶段就报错，而不是等到压缩时才发现放不下。
- `heuristic-v1`：ASCII 4 字符/token，非 ASCII（含 CJK/emoji）1.5 字符/token，向上取整；
  消息序列每条另加 4 token 固定开销。非 ASCII 保守高估。
- `PreparedContext.messages` 归一为 tuple、`manifest` 浅冻结；`estimated_tokens` 拒绝负值与 bool。
- `estimator_manifest()` 固定输出 `{"estimator": "heuristic-v1", "is_estimate": true}`，
  后续 manifest 直接复用它，避免各处手写估算器字段。

**M3-T2 已交付（2026-12-15）**

| 文件 | 内容 |
|---|---|
| `domain/errors.py` | `ArtifactNotFoundError`（引用合法但内容缺失） |
| `infrastructure/artifacts/refs.py` | `artifact:<sha256>` 格式化与解析；只接受 64 位小写十六进制 |
| `infrastructure/artifacts/store.py` | `FileArtifactStore`：内容寻址、幂等写入、临时文件 + `os.replace` 原子落盘 |
| `infrastructure/artifacts/memory.py` | `InMemoryArtifactStore`（测试与短生命周期演示） |
| 测试 | `tests/unit/test_artifacts.py` 18 条 |

```text
$ uv run pytest -q               559 passed
```

关键点：

- **引用本身不是路径**：`parse_artifact_ref` 只接受 `artifact:` + 64 位小写十六进制，
  因此 `artifact:../../etc/passwd` 这类输入在解析阶段就被拒绝，`get` 不会碰磁盘。
- **内容寻址**：相同内容得到相同引用，重复写入幂等；文件写在 `<root>/<sha256>`。
- **原子写入**：临时文件写完 `fsync` 后 `os.replace`，读者看不到半截文件；失败会清理临时文件。
- **两个实现同一协议**：`FileArtifactStore` 与 `InMemoryArtifactStore` 都通过 `ArtifactStore`
  结构检查；`get` 在内容缺失时抛 `ArtifactNotFoundError`（可诊断，不是 KeyError/FileNotFound）。

**M3-T3 已交付（2026-12-15）**

| 文件 | 内容 |
|---|---|
| `domain/context_engine.py` | `ProjectInstructions`（`source` / `content` / `sha256` / `size_bytes` + `to_manifest()`）、`ProjectInstructionsLoader` 协议 |
| `domain/errors.py` | `ProjectInstructionsError` |
| `infrastructure/instructions.py` | `FileInstructionsLoader`：只读 workspace 根 `AGENTS.md`；缺失返回 None；拒绝越界符号链接、目录、过大、非 UTF-8 |
| `config.py` | `[context] project_instructions_max_bytes`（默认 64000）+ `RAR_CONTEXT_PROJECT_INSTRUCTIONS_MAX_BYTES` |
| 测试 | `tests/unit/test_project_instructions.py` 12 条 + 配置 1 条 |

```text
$ uv run pytest -q               572 passed
```

关键点：

- **只读 workspace 根的受信路径**：路径 `resolve()` 后校验仍在 workspace 内，指向外部的符号链接被拒；
  嵌套 `AGENTS.md` 不加载（有测试断言子目录里的文件被忽略）。
- **缺失是正常情况**：没有 `AGENTS.md` 返回 `None`，不报错。
- **过大/非 UTF-8 显式报错**：不做静默截断（截断会悄悄改变指令语义）；上限可配置。
- **可追溯**：`to_manifest()` 输出 `source`、`sha256`、`size_bytes`，后续压缩 manifest 直接引用。

**M3-T4 已交付（2026-12-15）**

| 文件 | 改动 |
|---|---|
| `application/context_engine.py` | `DefaultContextEngine`：分层组装（runtime 指令 → 项目指令 → 会话消息）、工具 schema 计入预算、工具输出超限/超预算时裁剪到 artifact、纯函数不改 `state.messages` |
| `domain/errors.py` | `ContextBudgetExceeded`（带估算/可用值） |
| `application/agent_loop.py` | 接入 `context_engine` + `context_budget`；每步 `prepare()`，压缩时写 `context.compacted` 事件（attributes = manifest） |
| `application/services.py` | 装配 `DefaultContextEngine`（heuristic-v1、`FileInstructionsLoader`、`FileArtifactStore`、工具 schema 提供者） |
| 测试 | `test_context_engine.py` 13 条 + `test_agent_loop_context.py` 4 条 |

```text
$ uv run pytest -q               588 passed
```

关键点：

- **预算把一切计入输入**：runtime 指令、项目指令、会话消息、工具 schema 的估算 token 相加；
  超预算先按大小裁剪工具输出（存 artifact，消息留首尾片段 + 引用），仍超则抛
  `ContextBudgetExceeded`（显式失败，压缩循环里体现为 FAILED + 错误消息）。
- **纯函数**：裁剪只发生在 `PreparedContext.messages`，`state.messages` 保持完整原文；
  测试断言状态里的工具消息仍含完整秘密串，而发给模型的只有片段。
- **事件不泄漏原文**：`context.compacted` 的 manifest 只有 artifact 引用与 token 数，不含工具输出内容。
- **工具输出按两条触发线裁剪**：单条超过 `max_tool_output_tokens` 无论总预算如何都裁剪；
  整体超预算时按估算从大到小裁剪剩余工具消息。

**M3-T5 已交付（2026-12-16）**

| 文件 | 内容 |
|---|---|
| `domain/context_engine.py` | `SummaryFields`（8 字段，校验 + 列表归一为 tuple）、`Summarizer` 协议 |
| `application/summarizer.py` | `DeterministicSummarizer`（`structured-v1`）：只从消息、`state.facts`、工具调用参数与错误结果提取；`render_summary` |
| `application/context_engine.py` | 裁剪后仍超预算时：锚点 + 最近窗口选区（整组、不拆 tool 调用对）→ 摘要 → 保守降级；manifest 增加 `summary`、`omitted_message_ids`、`degraded`、`degradation_reason` |
| `application/services.py` | 装配 `DeterministicSummarizer` 与 `keep_recent_messages` |
| 测试 | `test_summarizer.py` 24 条 + `test_context_engine_summary.py` 14 条 |

```text
$ uv run pytest -q               618 passed
```

关键点：

- **摘要只来自事实**：goal 取最后一条 user 消息（或 facts.goal）；completed 取 assistant 文本；
  failed_attempts 解析工具结果 JSON 的 status/error；pending_calls 来自未完成的 tool_call
  与 `state.pending_approval`；files_changed/decisions/open_issues/next_step 来自 facts 与写工具参数。
  没有信息的字段保持空，不编造。
- **锚点**：最后一条 user 消息、未完成的 assistant 工具调用及其后续、最近一条工具错误所在组、
  最近窗口（按整组选取，不拆 assistant 调用与 tool 结果对）；`facts` 与 `pending_approval`
  通过 `run_state` system 消息注入上下文。
- **纯函数**：`state.messages` 不被改写，摘要消息只存在于 `PreparedContext`。
- **降级不静默**：摘要失败（异常或返回类型不对）→ `strategy=conservative_fallback`、
  `degraded=true`、`degradation_reason`；被省略的消息 id 记录在 `omitted_message_ids`；
  仍有锚点都放不下时抛 `ContextBudgetExceeded`。

**M3-T6 已交付（2026-12-16）**

| 文件 | 内容 |
|---|---|
| `benchmarks/case.py` | case 增加可选 `context` 预算覆盖与 `facts` 预置；断言新增 `compaction_strategy`、`context_within_budget`、`context_contains`、`summary_contains` |
| `benchmarks/runner.py` | 应用 case 预算覆盖、写入 facts、检查压缩策略/预算/摘要保留；报告增加 `context:` 指标行；`no_file_changes` 忽略 `.runtime/` |
| `benchmarks/cases/m3_long_context.yaml` | 长上下文用例：5 次 read_file（含 2.5KB 日志）+ 预置 facts + 小预算 |
| `examples/small_repo/data/notes.txt` | 长文本 fixture（40 行日志，约 2.5KB） |
| `docs/engineering-spec.md` | 回写为 **v0.4**：§6.5 实现要点、§9.6 M3 实现要点、§15 上下文断言与指标、目录树、ADR-0007 索引 |
| `docs/benchmarks.md` | 新增 context/facts 字段、4 类断言与长上下文用例说明 |

```text
$ uv run rar run --fixture benchmarks/cases/m3_long_context.yaml
PASS m3_long_context_retention  (termination=final_answer, steps=6, tool_calls=5)
  ✓ allowed_tools_only: 使用了 ['read_file', 'read_file', 'read_file', 'read_file', 'read_file']
  ✓ termination_is: 实际 final_answer，期望 final_answer
  ✓ compaction_strategy: 实际 ['trim_tool_outputs', 'trim_tool_outputs', 'trim_tool_outputs', 'structured_summary', 'structured_summary']，期望 structured_summary
  ✓ context_within_budget: 全部压缩结果在预算内
  ✓ context_contains: 最终上下文包含全部关键内容
  ✓ summary_contains: 摘要包含全部关键事实
  ✓ answer_contains: 答案包含全部关键内容
  ✓ no_file_changes: 工作区未被修改
  context: requests=6 before_tokens=3061 after_tokens=805 available_tokens=1200 strategy=structured_summary summarized=8 degraded=False

$ uv run ruff check .            All checks passed!
$ uv run ruff format --check .   106 files already formatted
$ uv run mypy src tests          Success: no issues found in 98 source files
$ uv run pytest -q               622 passed
```

**M3 退出条件与证据**

| 规范 §13 的退出条件 | 证据 | 状态 |
|---|---|---|
| 人工构造的超长会话可在预算内继续执行 | `m3_long_context_retention` 用例（`before_tokens 3061 → after_tokens 805 ≤ 1200`）；`test_context_engine_summary.py` | ✅ |
| 压缩后保留当前目标、关键决策、文件变化、未完成调用和下一步 | 用例 `context_contains` + `summary_contains`；`test_unresolved_call_and_latest_error_are_anchored`；`test_structured_summary_is_applied_when_over_budget` | ✅ |
| 压缩策略可替换，失败有保守降级和可观测事件 | `Summarizer` 协议（默认 `DeterministicSummarizer`）；`test_summarizer_error_falls_back_to_degraded_context`（`degraded=true` + `degradation_reason` + `omitted_message_ids`）；`context.compacted` 事件 | ✅ |
| benchmark 同时报告上下文规模、任务结果和信息保留情况 | `CaseReport.context_metrics` 与 `context:` 报告行；`summary_contains` 断言 | ✅ |

**M3 已知限制**（详见规范 §9.6 与 ADR-0007）：模型总结式压缩、确定性裁剪阶段、嵌套 `AGENTS.md`、
周期性/用户显式触发压缩均未实现。

**各工单的验收要点**

- **T1**：类型可构造、可校验；`Approval` 的 `args_digest` 必须 64 位十六进制；`ApprovalProvider` 是 Protocol。
- **T2**：判定顺序固定为 HIGH/CRITICAL → external_write → MEDIUM/local_write → LOW；
  前两条即使带 grant 也 deny；grant 必须同时匹配 `tool_call_id` 与 `args_digest`。
- **T3**：批准只执行一次；拒绝得到 `denied` 且循环继续；等待超时按拒绝处理并标 `reason=approval_timeout`；
  等待中取消 → `cancelled` 且租约释放；审批事件不得含参数原文（只记摘要前 12 位）。
- **T4**：`y` 执行、`n` 拒绝、空输入按拒绝；非交互模式默认拒绝；CLI 输出必须显示工具名、风险与参数摘要。
- **T5**：只有 `side_effect=none` 且 `error.retryable` 才重试，次数有上限；
  `run_command` 在外部取消时也要清理进程组（当前只在自身超时分支清理）；
  超时统一映射为 `status=timeout`，不得吞掉外层 `CancelledError`。
- **T6**：`sandbox_available=False` 时策略与文档都不得暗示已隔离；配置要求沙箱但不可用时**显式失败**。
- **T7**：故障注入覆盖"审批前/中/后"三处；`security.md` 写清威胁模型与已知限制。

**M2 退出条件**（规范 §13）与工单对应：

| 验收条件 | 由哪些工单覆盖 |
|---|---|
| 高风险样例在无批准时不执行，批准与精确调用绑定 | T2、T3 |
| 路径遍历、符号链接、超时、超大输出、遗留进程有自动化测试 | T5（超时/进程）、M1 已有（路径/输出） |
| 非幂等操作不因瞬时错误被盲目重试 | T5 |
| Sandbox 不可用时明确失败或按配置降级，不伪装已隔离 | T6 |

### 4.2 M3 Context Engineering

**状态：✅ M3 完成（T1–T6 于 2026-12-16 关闭）**

按 [ADR-0007](./adr/0007-context-compaction.md)：M3 做预算抽象、工具输出裁剪/artifact 化、
`AGENTS.md` 根目录加载、确定性结构化摘要、保守降级与 manifest。
**砍掉"确定性裁剪"阶段**（收益低、规则复杂且难验证），在 ADR 中记录理由。

| # | 工单 | 核心交付 | 依赖 |
|---|---|---|---|
| M3-T1 | Token 估算器与预算配置 | `TokenEstimator` 协议、`heuristic-v1`、`ContextBudget`/`PreparedContext` 类型、`[context]` 配置 | ✅ 2026-12-15 |
| M3-T2 | Artifact 存储 | `FileArtifactStore`（内容寻址，`<workspace>/.runtime/artifacts/`）、`InMemoryArtifactStore`、`artifact:<sha256>` 引用校验 | ✅ 2026-12-15 |
| M3-T3 | 项目指令加载 | `ProjectInstructionsLoader`：只读 workspace 根 `AGENTS.md`，记录来源、sha256 与大小上限 | ✅ 2026-12-15 |
| M3-T4 | ContextEngine 与循环接入 | `DefaultContextEngine.prepare`、工具输出裁剪到 artifact、预算估算含 schema/system、循环每步调用并写 `context.compacted` | ✅ 2026-12-15 |
| M3-T5 | 结构化摘要与保守降级 | `Summarizer` 协议、`DeterministicSummarizer`、锚点保留、degraded fallback | ✅ 2026-12-16 |
| M3-T6 | 长上下文 benchmark、规范 v0.4、关闭 M3 | 超长会话 case、信息保留断言、规范回写与退出条件对照 | ✅ 2026-12-16 |

**各工单的验收要点**

- **T1**：`available = max_input_tokens - reserved_output_tokens - safety_margin_tokens`
  必须为正；估算器 ASCII/CJK/空串/单调性有测试；manifest 标记 `estimator` 与 `is_estimate`；
  工具 schema 与 system 指令计入估算。
- **T2**：内容寻址（相同内容同 ref）；ref 必须是 `artifact:<64位hex>`，非法引用拒绝；
  缺失文件给出可诊断错误；路径不越出 artifact 根；测试用内存实现满足同一协议。
- **T3**：只从 workspace 根受信路径加载；文件缺失不报错；超过大小上限显式报错/截断；
  来源与 sha256 写入 manifest；**嵌套 `AGENTS.md` 不在范围**（写入已知限制）。
- **T4**：`prepare()` 不改 `state.messages`；不超预算时原样返回（`compaction_applied=false`）；
  超单条工具输出阈值即裁剪并存 artifact；循环改用 `PreparedContext.messages`；
  `context.compacted` 事件只带 manifest（不含原文）。
- **T5**：摘要字段与规范 §9.4 对齐；只从既有事实提取，不编造；
  锚点（system/当前目标/未完成调用/最近错误/`facts`）与最近窗口保留且不拆工具调用对；
  摘要失败 → 保守降级 + manifest `degraded=true`；仍超预算 → `ContextBudgetExceeded`。
- **T6**：新增超长会话 benchmark case；退出条件：人工构造的超长会话可在预算内继续；
  压缩后保留当前目标、关键决策、文件变化、未完成调用和下一步；
  压缩策略可替换、失败有保守降级和可观测事件；benchmark 报告上下文规模、任务结果和信息保留情况。

**已知限制（M3）**：模型总结式压缩、确定性裁剪阶段、嵌套 `AGENTS.md`、周期性/用户显式触发的压缩
均不在 M3（见 ADR-0007 §已知限制）。

### 4.3 M4 状态恢复与可观测性

**状态：✅ M4 完成（T1–T8 于 2026-12-21 关闭）**

开工决定：ADR-0008《持久化、恢复与可观测性》已接受，固定 SQLite schema v1、迁移规则、
Persistence 协议 v0.5（holder 显式 fencing）、loop checkpoint 点、未完成工具调用的恢复分类、
脱敏/查看器口径与崩溃点矩阵。

| 工单 | 内容 | 验收要点 | 依赖 | 状态 |
|---|---|---|---|---|
| M4-T1 | Persistence 类型与协议 v0.5 | `ClaimOutcome`/`ClaimResult`、持久化错误类型、`Persistence` 协议扩展（holder fencing、租约、approval、reclaim） | — | ✅ 2026-12-17 |
| M4-T2 | SQLite schema 与迁移 | schema v1、`schema_migrations` 向前迁移、未知版本拒绝、WAL/foreign_keys/busy_timeout、备份说明 | T1 | ✅ 2026-12-17 |
| M4-T3 | `SqlitePersistence` 核心 | `load` / `commit` 原子写状态+消息+事件、乐观版本冲突、事务内租约 fencing、`append_events` | T2 | ✅ 2026-12-17 |
| M4-T4 | SQLite 租约 guard 与 claim 去重 | `SqliteConversationGuard`（TTL/续租/释放/死进程接管）、claim/complete/reclaim 状态机、审批记录存取 | T1、T3 | ✅ 2026-12-21 |
| M4-T5 | Loop checkpoint 与 claim 接入 | 可选 `persistence`、事件缓冲、规范 §10.1 的 checkpoint 点、模型/工具 intent 与结果原子提交、claim/complete、`LeaseLostError` 停止 | T3、T4 | ✅ 2026-12-21 |
| M4-T6 | Resume 与未知副作用 | `resume_conversation` / `rar resume`：未完成工具调用分类、只读工具重试、有副作用未知结果 → `UNKNOWN_OUTCOME` + `WAITING_APPROVAL` 且不重放 | T4、T5 | ✅ 2026-12-21 |
| M4-T7 | 可观测性 | 脱敏事件 sink/边界、`rar runs list` / `rar runs show`（`--json`）、`docs/security.md` 文件保护与迁移说明 | T3（可与 T6 并行） | ✅ 2026-12-21 |
| M4-T8 | 崩溃故障注入、规范 v0.5、关闭 M4 | ADR-0008 §7 崩溃点矩阵全覆盖、"未知副作用不重放"的故障注入测试、规范回写与退出条件对照 | 全部 | ✅ 2026-12-21 |

**M4-T8 已交付（2026-12-21）**

| 文件 | 内容 |
|---|---|
| `tests/failure_injection/test_crash_faults.py`（新） | 9 条崩溃点故障注入：Crash(BaseException) 模拟进程消失 |
| `docs/engineering-spec.md` | 回写为 **v0.5**：§6.7 Persistence v0.5、§6.8 脱敏/查看器、§10 checkpoint/claim/resume、目录树、配置示例 |
| `docs/plan.md`、`docs/security.md`、README、CHANGELOG、架构图 | M4 关闭证据、限制与状态更新 |

```text
$ uv run ruff check .            All checks passed!
$ uv run ruff format --check .   127 files already formatted
$ uv run mypy src tests          Success: no issues found in 119 source files
$ uv run pytest -q               739 passed
```

**崩溃点矩阵 → 测试映射**

| ADR-0008 §7 崩溃点 | 测试与结果 |
|---|---|
| model intent 已提交、响应未回 | `test_crash_after_model_intent_committed_reinvokes_model`：DB 最后事件 model.requested、状态 RUNNING；resume 重新调用模型并完成 |
| model 响应已回、commit 前 | `test_crash_after_response...`：assistant 消息未提交；resume 重做该步，恰好一次完成 |
| 工具 claim 前 | `test_crash_before_claim_leaves_no_claim...`：无 tool_call 行；resume 重新走策略并执行一次 |
| claim 已提交、只读工具执行中 | `test_crash_after_claim_for_read_only_tool...`：resume `reclaim` (attempts=1) 重试成功，共执行 2 次（含崩溃那次） |
| claim 已提交、有副作用工具执行中 | `test_crash_after_claim_for_side_effect_tool_goes_manual_no_replay`：UNKNOWN_OUTCOME、WAITING_APPROVAL、tool.unknown_outcome；resume 不调用模型、不再执行 |
| complete 已提交、tool 消息 commit 前 | `test_crash_after_complete_before_tool_message...`：resume 用存储结果补消息，不再执行 |
| 已成功记录的副作用调用 | `test_completed_side_effect_result_is_not_replayed_after_crash`：执行次数保持 1，不重复审批 |
| 审批通过后、claim 前 | `test_crash_after_approval_before_claim...`：approval 表记录保留，resume 直接 ALLOW（approver 0 次请求） |
| 压缩 commit 后 | `test_crash_after_compaction_commit...`：context.compacted manifest 可读；resume 重建上下文并完成 |

**M4 退出条件与证据**

| 规范 §13 M4 验收 | 证据 | 状态 |
|---|---|---|
| 模型前后、工具前后、compaction 后崩溃均恢复到一致状态 | 上表 9 条 failure_injection + T5/T6 单元/集成测试 | ✅ |
| 已成功记录的副作用调用恢复后不重复执行 | `test_completed_side_effect_result_is_not_replayed_after_crash`（call 执行次数=1、无新审批请求） | ✅ |
| 结果未知的调用转人工、不自动重放 | `test_crash_after_claim_for_side_effect_tool...` + `test_resume.py::test_claimed_side_effect...`（重复 resume 不重复） | ✅ |
| 仅凭 run ID 查看步骤、耗时、错误、审批和压缩记录 | `RunViewer.get_run(run_id)`、`rar runs show`（含 compaction manifest/approval/timeline） | ✅ |
| SQLite 持久化、迁移、事务、租约 fencing、claim/dedup | T1–T7 测试（`test_sqlite_schema/persistence/claim/guard`, `test_agent_loop_persistence`） | ✅ |
| 规范 v0.5 回写 | `docs/engineering-spec.md` Draft v0.5 | ✅ |
| 全部门禁与 CI | 739 tests；ruff/format/mypy/CI 全绿 | ✅ |

**M4 已知限制（保留说明）**：`tool_call.call_id` 是全局主键（跨 run 复用需唯一）；
持久化默认关闭（`[persistence] enabled=true` / `rar ask --persist` 启用）；
未知副作用只做了停止/标记，没有自动补偿或人工解除命令；SQLite 文件含明文会话内容；
单机租约/本机 PID 判活；不做外部 tracing 后端；模型总结式压缩（M3 限制）仍不在范围。

**M4-T7 已交付（2026-12-21）**

| 文件 | 内容 |
|---|---|
| `domain/redaction.py` | `redact_event` / `redact_value` / `redact_text`：递归脱敏 attributes（敏感 key + sk-/ghp_/Bearer/key=value 模式）、字符串截断到默认 500 字符 |
| `application/event_sinks.py` | `RedactingEventSink` 包装任意 sink；`AgentService` 默认把实时事件的 sink 包装为 RedactingEventSink |
| `infrastructure/persistence/sqlite.py` | 事件写入数据库前（commit 与 append_events）再次脱敏（持久化边界防御） |
| `application/run_viewer.py` | 只读 `RunViewer`：`list_runs(limit)`、`get_run(conversation_or_run)`，摘要/事件/工具调用/审批数据模型与 `render_detail`/`render_summary`；不写库 |
| `interfaces/cli.py` | `rar runs list --limit --json`、`rar runs show <conversation_or_run> --json`；`ask/resume --show-events` 展示前脱敏 |
| 测试 | `tests/unit/test_event_redaction.py` 5 条 + `tests/unit/test_run_viewer.py` 5 条 + `tests/e2e/test_runs_cli.py` 5 条 |

```text
$ uv run pytest -q               730 passed
```

要点：

- 事件 attributes 中的 `api_key`/`password`/`token`/`authorization` 等 key 直接替换 `[REDACTED]`；
  sk-/ghp_/Bearer/key=value 模式匹配替换；字符串属性截断到 ≤500 字符；嵌套 list/dict 递归处理。
- 持久化边界同样脱敏：即使绕过 `RedactingEventSink` 直接 `commit`/`append_events`，数据库里也没有原密钥；
  `AgentService` 的实时 sink 也先脱敏。
- `RunViewer` 只 SELECT；`rar runs list` 摘要含 run_id/conversation/status/step/last_event/计数；
  `rar runs show` 展示时间线（步骤、耗时、审批事件、compaction manifest、终止原因）、工具调用与审批记录。
- 查看器输出测试确认敏感属性不出现（`[REDACTED]` 出现）、JSON 可解析；list/show 前后数据库行与 version 未变。

**M4-T6 已交付（2026-12-21）**

| 文件 | 内容 |
|---|---|
| `application/resume.py` | `ResumeOutcome`、`resume_conversation(persistence, conversation_id, *, loop, limits)`：终态拒绝、CREATED 正常开始、RUNNING/WAITING_APPROVAL 走 `loop.resume`；人工处理结果（`result=None` + `unknown_outcome_call_ids`） |
| `application/agent_loop.py` | `DefaultAgentLoop.resume()`：接管租约 → `run.resumed`（attributes 记录 old_holder）→ 处理未解题 tool_call → 继续主循环；`_unresolved_tool_calls` 分类；side_effect≠none 的 CLAIMED/RUNNING → `UNKNOWN_OUTCOME` + tool 消息 + `WAITING_APPROVAL` + `ManualInterventionRequired`；只读工具 `reclaim` 后 preclaimed 重试；`preclaimed` 完成路径 |
| `domain/persistence.py`、`infrastructure/persistence/sqlite.py` | `lookup_claim(call_id)` 只读查询（restore 分类） |
| `domain/errors.py`、`domain/events.py` | `ManualInterventionRequired`、`EventType.TOOL_UNKNOWN_OUTCOME`（`tool.unknown_outcome`） |
| `application/services.py`、`config.py` | `[persistence] enabled=false` / `path=.runtime/state.db`、`RAR_PERSISTENCE_ENABLED` / `RAR_PERSISTENCE_PATH`；持久化启用时 AgentService 默认用 `SqliteConversationGuard` + `SqlitePersistence`；`AgentService.resume(conversation_id)` |
| `interfaces/cli.py` | `rar ask --persist`；`rar resume <conversation_id>`（终态/不存在报错；人工处理退出码 2）；ask/resume 输出会话与 run ID |
| 测试 | `tests/unit/test_resume.py` 11 条 + `tests/e2e/test_resume_cli.py` 4 条 |

```text
$ uv run pytest -q               716 passed
```

关键点：

- **恢复分类**：无 claim → 重新走 Policy/审批→claim→执行；已有 SUCCEEDED/FAILED 结果 → 补 tool 消息不执行；
  CLAIMED/RUNNING 且 `side_effect=none` → `reclaim_tool_call`（attempts+1）后重试；CLAIMED/RUNNING 且有副作用
  → 标记 `UNKNOWN_OUTCOME`、补未知结果 tool 消息、`WAITING_APPROVAL`、`tool.unknown_outcome` 事件、停止且不调用模型。
  再次 resume 会识别 pending 的 unknown 消息并继续返回人工处理，不重复追加 tool 消息。
- **审批恢复**：WAITING_APPROVAL 重新进入审批；已记录到 approval 表的授权在 resume 时加载，凭即可直接 ALLOW，不重复询问（测试用 ScriptedApprover 确认 0 次请求）。
- **租约**：活跃 lease 的 resume 被 `ConversationBusyError` 拒绝；旧 holder 死亡可接管，`run.resumed` 记录 old_holder。
- **默认兼容性**：SQLite 持久化默认关闭（M1–M3 内存路径不变）；`[persistence] enabled=true`、`RAR_PERSISTENCE_ENABLED`、`rar ask --persist` 启用；
  `rar resume` 自动启用。默认关闭是在接入时发现现有 e2e 多会话复用 `call_ls` 与 ADR schema 的全局 `call_id` 主键冲突后作出的兼容选择（见已知限制）。
- **已知限制**：`tool_call.call_id` 目前是全局主键（ADR-0008 v1）；启用持久化时须保证不同 run 的 call_id 唯一。
  跨 run 复用同一 call_id 会触发 run/tool/args_digest 不一致错误；后续如需跨 run 复用，应迁移为 `(run_id, call_id)` 复合键。

**M4-T5 已交付（2026-12-21）**

| 文件 | 内容 |
|---|---|
| `application/agent_loop.py` | 可选 `persistence`：事件缓冲 + `_checkpoint`、8 类 checkpoint、tool preflight → claim → execute → complete、审批记录、终态/取消/ProviderError 都 checkpoint、`LeaseLostError` 向上抛、`_finish` 改为 async |
| `application/tool_registry.py`、`domain/protocols.py` | `preflight(call, ctx)`：只做策略判定不执行工具；`invoke` 仍是唯一执行入口并重新判定 Policy |
| `infrastructure/persistence/sqlite.py` | claim 既有记录时校验 run/tool/args_digest 一致，不一致拒绝复用（防结果替换） |
| 测试 | `tests/unit/test_agent_loop_persistence.py` 8 条 + claim 参数不一致回归 1 条 |

```text
$ uv run pytest -q               701 passed
```

要点：

- **checkpoint 点**：run.started 后；每次 model.requested 后（调用 provider 之前，测试在 provider 内查库确认
  `model.requested` 已提交、状态 RUNNING）、assistant 消息与 model.responded 之后；tool.proposed 后
  （工具内部查库确认 claim=CLAIMED 与 tool.proposed 已提交）；tool 结果消息之后；进入
  WAITING_APPROVAL 与审批决定之后；终态（含 ProviderError / CancelledError）之后。
- **claim 时机**：preflight ALLOW 才先 claim 再 invoke；REQUIRE_APPROVAL 时审批通过前
  `tool_call` 行数为 0（测试在 approver 内查询），批准后 `record_approval` → approved checkpoint → claim；
  DENY 不创建 claim。
- **已有终态 claim 复用**：预先写入 SUCCEEDED claim 后运行，工具 execute 调用次数为 0，模型看到存储结果。
- **LeaseLostError**：中途租约过期时 `run()` 直接抛 `LeaseLostError`（不是 FAILED 结果），
  数据库停在最后一个 checkpoint（RUNNING、未提交的 assistant 消息不入库）。
- **`persistence=None` 行为不变**：测试断言 state.version 仍为 0；原有 692 条测试全部通过。
- **服务/CLI 仍未接 SQLite persistence**（T6/T7 处理 resume、查看器与默认装配）。

**M4-T4 已交付（2026-12-21）**

| 文件 | 内容 |
|---|---|
| `infrastructure/persistence/guard.py` | `SqliteConversationGuard`：实现 `ConversationGuard`；acquire 写租约、后台心跳续租（默认 ttl/3）、release 取消心跳并只删自己的租约；`assert_held` 同步校验 |
| `infrastructure/persistence/sqlite.py` | 追加 `claim_tool_call` / `complete_tool_call` / `reclaim_tool_call`、`record_approval` / `list_approvals`、同步 `assert_lease_held` |
| 测试 | `tests/unit/test_sqlite_claim.py` 18 条 + `tests/unit/test_sqlite_guard.py` 10 条 |

```text
$ uv run pytest -q               692 passed
```

要点：

- **claim/dedup**：新记录必须 `state=CLAIMED`；第二次 claim 返回既有 outcome/result，不插入新行、
  不改 attempts。`complete` 按 `ToolResultStatus` 映射（success→SUCCEEDED，error/denied/timeout→FAILED，
  cancelled→CANCELLED，unknown_outcome→UNKNOWN_OUTCOME）；相同结果重复完成幂等，结果不同
  `PersistentStateError`；`reclaim` 只允许 CLAIMED/RUNNING，attempts += 1。
- **租约 fencing 覆盖所有写入**：claim/complete/reclaim/record_approval 都在同一事务内先校验
  holder+有效期；测试覆盖冒名 holder 与过期租约均拒写且不留痕迹。
- **guard**：同一 holder 重复 acquire 幂等；未过期且旧进程活着的租约第二个 holder 抛
  `ConversationBusyError`；进程死亡或 TTL 过期可接管（`pid_alive` 可注入）。
- **心跳**：测试用注入时钟证明原 TTL 过后租约仍有效（心跳续租到新过期时间），release 后清零；
  租约丢失时心跳安静退出。
- **审批记录**：`Approval` 存入 approval 表；相同 approval_id 且内容一致幂等，内容不同报冲突；
  `list_approvals(run_id)` 按 run 隔离、按 granted_at/approval_id 排序。
- 测试中发现：guard 测试默认 `pid_alive` 把假 holder 的 pid 判为死亡（确实不存在）→ 会允许
  接管；测试显式注入 `pid_alive=lambda pid: True` 来验证"活着时的 fail-closed"。

尚未实现（T5 起）：loop checkpoint/事件缓冲/claim 接入、resume、查看器。

**M4-T3 已交付（2026-12-17）**

| 文件 | 内容 |
|---|---|
| `infrastructure/persistence/sqlite.py` | `SqlitePersistence`：`load`、原子 `commit(state, expected_version, events, holder=...)`、`append_events`；租约底层读写（`acquire_lease` / `renew_lease` / `release_lease` / `lease_holder`，含过期/死进程接管语义） |
| `infrastructure/persistence/__init__.py` | 导出 `SqlitePersistence` |
| 测试 | `tests/unit/test_sqlite_persistence.py` 13 条 |

```text
$ uv run pytest -q               664 passed
```

要点：

- `commit` 单事务：`BEGIN IMMEDIATE` → 租约校验（holder 匹配且未过期）→ 乐观版本校验 →
  conversation/run_state/message 写入 → 事件追加 → COMMIT；任一失败全部回滚。
  冲突抛 `LeaseLostError` / `VersionConflict`，不留部分写入（有重复 event_id 回滚测试）。
- 消息整表替换（按 `seq`），`load` 重建 `ConversationState` 的全部字段；缺失会话返回 None；
  损坏的 JSON 报 `PersistenceError`。
- `append_events` 仅遥测：不需要租约/版本，不改会话状态。
- 租约底层：TTL 过期可接管；持有进程死亡可接管；未过期的冒名 holder 抛 `ConversationBusyError`；
  续租只允许当前 holder；`release_lease` 不会删别人的租约。
- 测试发现并修复：`Message.metadata` / `Event.attributes` 是 `MappingProxyType`，`json.dumps`
  默认会把它变成字符串；持久化前递归归一化为普通 dict。

尚未实现（T4 起）：`SqliteConversationGuard` 心跳、tool claim/complete/reclaim、审批记录存取、
loop checkpoint 与 resume。

**M4-T2 已交付（2026-12-17）**

| 文件 | 内容 |
|---|---|
| `infrastructure/persistence/schema.py` | schema v1 DDL（8 张表 + 3 个索引）、连续迁移清单 `MIGRATIONS`、`SCHEMA_VERSION=1`、`Migration` dataclass |
| `infrastructure/persistence/database.py` | `SqliteDatabase`：短连接、`foreign_keys=ON`、`busy_timeout=5000`、初始化启用 WAL；`apply_migrations` 在一个 `BEGIN IMMEDIATE` 事务内应用迁移 |
| `infrastructure/persistence/__init__.py` | 对外导出 |
| `docs/security.md` | SQLite 文件权限/备份/迁移说明；更新 M3/M4 相关已知限制 |
| 测试 | `tests/unit/test_sqlite_schema.py` 10 条 |

```text
$ uv run pytest -q               651 passed
```

要点：

- 新库 `initialize()` → schema 1；重复调用幂等；目录自动创建。
- 数据库版本高于代码支持（如 99）→ `SchemaVersionError(found, supported)`，不写入任何东西。
- 迁移失败时 DDL 与 `schema_migrations` 版本行一起回滚（有断 SQL 的测试）。
- 外键 `ON DELETE CASCADE` 已启用并有测试：删 conversation 同时清掉 run_state/message。
- 还没有 `SqlitePersistence`（T3）、租约/claim 实现（T4）。

**M4-T1 已交付（2026-12-17）**

| 文件 | 内容 |
|---|---|
| `domain/persistence.py` | `Persistence` 协议 v0.5（holder fencing 的 commit/claim/complete/reclaim、租约、审批、reclaim）、`ClaimOutcome`、`ClaimResult`（outcome 与 record/result 一致性校验） |
| `domain/errors.py` | `PersistenceError` 基类、`VersionConflict`、`SchemaVersionError`、`PersistentStateError` |
| `domain/__init__.py` | 导出新类型；结构守卫新增 `persistence.py` |
| 测试 | `tests/unit/test_persistence_types.py` 19 条 |

```text
$ uv run ruff check .            All checks passed!
$ uv run ruff format --check .   108 files already formatted
$ uv run mypy src tests          Success: no issues found in 100 source files
$ uv run pytest -q               641 passed
```

要点：

- 所有改变持久化状态的方法都显式接收 keyword-only `holder`；协议文档写明实现必须在同一事务内校验租约与乐观版本。
- `ClaimResult` 在构造期强制 outcome 与 `record.state` 匹配，terminal/unresolved outcome 必须带既有 `ToolResult`，`result.call_id` 必须一致。
- `LeaseLostError` 复用已有定义；新增的四类持久化错误均为 `DomainError` 子类。
- 本轮只有类型与协议，还没有 SQLite 实现（T2/T3）。

**M4 关键决定（详见 ADR-0008）**

- **SQLite**：标准库 `sqlite3` + `asyncio.to_thread`，短连接，WAL + `BEGIN IMMEDIATE`；
  schema 版本在 `schema_migrations`，只向前迁移，旧库可诊断升级、新库版本过高拒绝加载。
- **fencing 显式化**：`commit` / `claim_tool_call` / `complete_tool_call` / `reclaim_tool_call`
  都带 `holder`，在同一事务内校验租约和乐观版本；不匹配抛 `LeaseLostError` / `VersionConflict`，
  不写入。`state.version` 更新为 `commit()` 返回值。
- **checkpoint**：循环只缓冲事件，在 run 开始、模型调用前后、工具调用前后、审批进出与终态
  调用 `commit(state, version, buffered_events)`；工具执行前 claim、执行后 complete，
  审批批准先落 `approval` 表。
- **恢复**：`load()` + 重新接管租约（过期或原进程死亡才允许）→ 按 tool_call 表分类处理未完成
  的 assistant 工具调用；无副作用工具可 `reclaim` 重试；有副作用且结果未知时标记
  `UNKNOWN_OUTCOME`、转 `WAITING_APPROVAL`、写事件并停止，**绝不自动重放**。
- **可观测性**：事件属性脱敏与截断；`rar runs list/show` 只读 SQLite 时间线；会话内容仍是
  明文数据库文件，需权限与备份说明。
- **不在 M4**：分布式租约/多主机、自动补偿未知副作用、跨 run 的 parent 关系、外部 tracing 后端、
  迁移回滚（用备份）。

**退出条件**：规范 §13 M4 的崩溃点全覆盖；"结果未知的副作用不自动重放"有故障注入测试；
规范回写 v0.5；全部门禁与 CI 通过。

### 4.4 M5 Coding Agent 最小闭环（stretch，已批准启动）

**状态：✅ M5 完成（T1–T5 于 2026-12-21 关闭）**

开工决定：用户明确要求继续全部开发计划；M4 已关闭。按原 §4.4 最小范围实现 ADR-0009：
patch + 测试反馈闭环，M6 只做 Skills；MCP/subagent 继续不纳入。

| 工单 | 内容 | 验收要点 | 状态 |
|---|---|---|---|
| M5-T1 | WorkspaceGuard / Git 状态保护 / `[coding]` 配置 | 初始快照 + 未提交改动保护 + 路径/符号链接边界 + unified diff | ✅ 2026-12-21 |
| M5-T2 | `apply_patch` 工具 | unified diff 解析、全量校验后原子写、失败回滚、拒绝二进制/rename/越界/敏感文件 | ✅ 2026-12-21 |
| M5-T3 | `run_tests` 工具与测试反馈 | 复用 RunCommandTool；失败返回 exit_code/output；配置 test_command / timeout；无 shell | ✅ 2026-12-21 |
| M5-T4 | plan/execute 模式 + CLI diff/测试结果 | plan 只暴露只读工具；CLI `ask --plan`；完成声明输出真实 diff 与测试摘要 | ✅ 2026-12-21 |
| M5-T5 | Coding benchmark 与规范 v0.6、关闭 M5 | fixture + 三类任务（bug fix / small feature / refactor）通过；报告 diff/file_contains；规范回写 | ✅ 2026-12-21 |

**M5 关键决定（ADR-0009）**：`apply_patch`/`run_tests` 均为 `MEDIUM`/`LOCAL_WRITE`，走 Policy 与审批
（benchmark 用例可预批准）；WorkspaceGuard 拒绝覆盖 git 未提交文件与运行中漂移，检测映射复用路径
边界；修复循环复用 `RunLimits`（max_steps/deadline/max_tool_calls）；plan 模式仅注册只读工具；
不支持自动回滚/git commit，diff 解析仅普通文本修改/新建。

**M5 已交付（2026-12-21）**

| 文件 | 内容 |
|---|---|
| `infrastructure/tools/workspace.py` | `WorkspaceGuard`：初始快照哈希、git status 未提交路径保护、运行中漂移保护、真实 `unified_diff()` |
| `infrastructure/tools/patch.py` | `parse_unified_diff`、`ApplyPatchTool`（unified diff 修改/新建、精确 context、全量校验后原子写与回滚、路径/敏感/符号链接边界、guard 检查） |
| `infrastructure/tools/tests.py` | `RunTestsTool`：`[coding] test_command` + 相对 targets，复用 `RunCommandTool` 的无 shell/进程组/超时/输出上限；失败带 exit_code/output |
| `config.py`、`application/services.py`、`interfaces/cli.py` | `[coding] mode/test_command`、`RAR_CODING_MODE`；coding tools 按审批人/预批准注册；plan 模式只注册只读工具；`ask --plan`；`last_workspace_diff()` / `last_test_results()`，CLI 完成声明打印真实 diff 与测试结果 |
| `benchmarks/case.py`、`runner.py` | case 支持 `allowed_medium_tools`（仅 benchmark 预批准）、`file_contains` 断言、报告 `workspace_diff` |
| `examples/coding_repo/` + `benchmarks/cases/m5_*.yaml` | fixture 与三类任务：`m5_bug_fix_add`、`m5_small_feature_slugify`、`m5_refactor_summarize`（FakeProvider 离线重放真实 patch + pytest） |
| 测试 | `test_workspace_guard.py`、`test_apply_patch_tool.py`、`test_run_tests_tool.py`、`test_coding_service.py`、`test_coding_benchmarks.py` |

```text
$ uv run pytest -q               761 passed
```

三个 benchmark 用例都通过：bug fix / small feature / refactor 均 `apply_patch` → `run_tests`（真实 pytest 输出含 passed）→ 文本答案；报告包含工作区真实 diff；`file_contains` 验证最终文件内容。测试结果摘要由 `AgentService` 从 run_tests 工具结果提取，CLI 输出 diff 与最后一次测试结果；plan 模式仅暴露只读工具。

**M5 已知限制**：不自动回滚 patch、不自动 git commit；unified diff 仅支持普通文本修改/新建（不支持删除/重命名/二进制）；
`run_tests` 执行测试代码需审批/预批准（不是容器沙箱）；恢复后 `WorkspaceGuard` 重新基线，可能把之前已修改未提交的文件视为当前基线/脏（未持久化 workspace 基线）；仍无真实模型 smoke（无密钥）；不修改任务范围外文件依赖 write_roots 与补丁路径/敏感路径边界，非强隔离。

### 4.5 M6 Skills 扩展（stretch，已批准最小范围）

**状态：✅ M6 完成（2026-12-21，项目全部开发计划关闭）**

| 工单 | 内容 | 结果 |
|---|---|---|
| M6-T1 | Skills 领域类型 + FileSkillLoader | `Skill`（name/description/version/content/source/sha256）、frontmatter 校验、排序、大小上限、路径/符号链接边界 | ✅ |
| M6-T2 | 信任过滤 + 上下文注入 | `SkillsInstructionsLoader` 只注入 `[skills] trusted` 列名技能，与根 `AGENTS.md` 组合；计入上下文预算；不改核心循环 | ✅ |
| M6-T3 | AgentService/配置 + 动态加载 | `[skills] enabled=false/dir/trusted/max_bytes`、`RAR_SKILLS_ENABLED`；每次 prepare 重新加载（版本变更即生效） | ✅ |
| M6-T4 | 测试、规范 v0.7、发布文档 | `test_skills.py` 10 条；`docs/release.md` 干净环境复现、已知限制、发布说明；项目版本 0.6.0 | ✅ |

**M6 关键决定（ADR-0010）**：技能是只读 markdown 指令包（无脚本执行）；默认 disabled + 显式 trusted
才注入；未信任/非法/越界/符号链接/非 UTF-8/超限技能报错或忽略；MCP/Subagent/FastAPI 明确不纳入
本次（按原 §4.4 最小范围）。Skill 内容追加到项目 instructions（`## Skill: name@version`），
source 记录版本、sha256 记录内容；运行时重新加载实现动态更新。
## 5. 风险登记

| 风险 | 影响 | 缓解 |
|---|---|---|
| FakeProvider 过度拟合，真实适配器一接就崩 | M1 验收失真 | 契约套件对两个实现共用；T7 必须过 T3 的套件 |
| M1 无审批的 `run_command` 成为安全洞 | 越权执行 | 白名单 + 禁 shell + cwd 约束，M2 收紧前不对外使用 |
| 上下文预算缺失导致工具输出撑爆请求 | M1 演示失败 | 硬截断 + `output_too_large`，M3 前不加载大文件 |
| 审批在 M2/M4 之间的语义不一致 | 数据不一致 | D7 已明确边界，M4 开工前先更新 ADR-0002 |
| M3 压缩无限膨胀 | 进度失控 | §4.2 的三件事硬边界，超出即开新 ADR |
| Python 3.14 生态兼容 | 工具链阻塞 | 优先 uv 受管 3.13；若阻塞则在 ADR 记录并固定版本 |
| 单人节奏下 M3/M4 半途而废 | 项目烂尾 | 每个里程碑独立可交付；M2 结束时项目已可用 |

## 6. 进度与下一步

当前进度：**M1–M6 全部完成（2026-12-21），项目开发计划关闭**，
仓库为 <https://github.com/Akashaf-coder/reliable-agent-runtime>（私有）。
771 个测试，规范 v0.7。MCP/Subagent/FastAPI 为明确的后续非范围（ADR-0010）。

1. ~~确认 T1 前置选择（uv 或 venv）~~ → 已选 uv，见 §3.4。
2. ~~执行 T1，产出可运行的脚手架与 CI~~ → 已完成，证据见 §3.3。
3. ~~T2（领域类型与错误协议）~~ → 已完成，证据见 §3.3。
4. ~~T3（Provider 契约 + FakeProvider）~~ → 已完成，证据见 §3.3。
5. ~~T5（ToolRegistry + `read_file` / `search_text`）~~ → 已完成，证据见 §3.3。
6. ~~T4（确定性 AgentLoop）~~ → 已完成，证据见 §3.3。
7. ~~T7（OpenAI-compatible 适配器）~~ → 已完成，证据见 §3.3；真实端点冒烟待有密钥时手动跑。
8. ~~T8（CLI + 配置 + benchmark 种子）~~ → 已完成，证据见 §3.3。
9. ~~T6（受限 `run_command`）~~ → 已完成，证据见 §3.3。
10. ~~T9（规范回写 v0.2）~~ → 已完成，M1 关闭，退出条件对照见 §3.5。
11. ~~M2 规划与审批协议~~ → ADR-0006 已定稿，工单见 §4.1。
12. ~~M2-T1（审批领域类型与协议）~~ → 已完成，证据见 §4.1。
13. ~~M2-T2（策略升级）~~ → 已完成，证据见 §4.1。
14. ~~M2-T3（循环审批流程）~~ → 已完成，证据见 §4.1。
15. ~~M2-T4（CLI 交互式审批）~~ → 已完成，证据见 §4.1。
16. ~~M2-T5（工具执行治理）~~ → 已完成，证据见 §4.1。
17. ~~M2-T6（沙箱接口与显式降级）~~ → 已完成，证据见 §4.1。
18. ~~M2-T7（故障注入、文档与规范回写 v0.3）~~ → 已完成，M2 关闭，证据见 §4.1。
19. ~~M3 规划~~ → ADR-0007 已定稿，工单见 §4.2。
20. ~~M3-T1（Token 估算器与预算配置）~~ → 已完成，证据见 §4.2。
21. ~~M3-T2（Artifact 存储）~~ → 已完成，证据见 §4.2。
22. ~~M3-T3（项目指令加载）~~ → 已完成，证据见 §4.2。
23. ~~M3-T4（ContextEngine 与循环接入）~~ → 已完成，证据见 §4.2。
24. ~~M3-T5（结构化摘要与保守降级）~~ → 已完成，证据见 §4.2。
25. ~~M3-T6（长上下文 benchmark、规范 v0.4、关闭 M3）~~ → 已完成，M3 关闭，证据见 §4.2。
26. ~~M4 规划~~ → ADR-0008 已定稿，工单见 §4.3。
27. ~~M4-T1（Persistence 类型与协议 v0.5）~~ → 已完成，证据见 §4.3。
28. ~~M4-T2（SQLite schema 与迁移）~~ → 已完成，证据见 §4.3。
29. ~~M4-T3（`SqlitePersistence` 核心）~~ → 已完成，证据见 §4.3。
30. ~~M4-T4（SQLite 租约 guard 与 claim 去重）~~ → 已完成，证据见 §4.3。
31. ~~M4-T5（Loop checkpoint 与 claim 接入）~~ → 已完成，证据见 §4.3。
32. ~~M4-T6（Resume 与未知副作用）~~ → 已完成，证据见 §4.3。
33. ~~M4-T7（可观测性：脱敏与 runs 查看器）~~ → 已完成，证据见 §4.3。
34. ~~M4-T8（崩溃点故障注入、规范 v0.5、关闭 M4）~~ → 已完成，M4 关闭，证据见 §4.3。
35. ~~M5-T1…T5（Coding Agent 闭环）~~ → 已完成，M5 关闭，证据见 §4.4。
36. ~~M6-T1…T4（Skills 最小范围、规范 v0.7、发布文档）~~ → 已完成，M6 关闭，项目全部开发计划完成。
37. **项目状态：M1–M6 关闭；后续无承诺范围**（MCP/Subagent/FastAPI 可在未来按需求另开 ADR）。
6. 原计划让 T4 提前实现 `heuristic-v1` token 估算（见 §4.2）；若 T4 只需要"粗预算校验"，可延到 M3，届时按实际决定。
5. 每次工单收尾时更新本文档的状态列与"实际执行证据"。
6. M1 全部完成后执行 T9，把三个 ADR 的决议回写进 `docs/engineering-spec.md`（v0.2）。

## 3.5 M1 退出条件对照（2026-11-16）

规范 §13 的 M1 验收五条，逐条给出证据：

| # | 验收条件 | 证据 | 状态 |
|---|---|---|---|
| 1 | Agent 能在示例仓库中读取、搜索并回答代码问题 | `rar run --fixture benchmarks/cases/m1_repo_qa.yaml` → PASS（search_text + read_file + 答复） | ✅ |
| 2 | FakeProvider 可确定性驱动「模型—工具—模型—完成」闭环 | `tests/unit/test_agent_loop.py`、`tests/e2e/test_fake_loop.py` | ✅ |
| 3 | 未知工具、错误参数、工具失败、步骤上限和取消均有结构化结果 | 同上 + `tests/integration/test_command.py`、`test_fs_scope.py` | ✅ |
| 4 | Provider 与 Tool 可替换，核心测试不访问真实网络 | 契约套件 5 条 × 2 个 Provider 实现；`tests/conftest.py` 默认禁用网络 | ✅ |
| 5 | README 能让新环境完成安装和演示；CI 执行 lint、type check、tests | README 快速开始 + 演示实跑输出；CI 四道门禁全绿 | ✅ |

**未验证项（不阻塞 M1 关闭，但必须记录）**：

- 真实模型的 `rar ask` 实跑（本机无凭据）。CLI 路径由 e2e 测试用 FakeProvider 覆盖，
  真实端点的响应差异仍需一次实跑确认。
- `run_command` 的符号链接逃逸：已知限制，M2 用沙箱处理。
