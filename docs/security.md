# Security

> 状态：M2 结束时的安全说明（2026-12-15）
> 上游：[engineering-spec.md](./engineering-spec.md) §8、[ADR-0006](./adr/0006-approval-protocol.md)
> 本文写清**威胁模型、各层控制与仍然存在的限制**；不声称"完全安全"（规范 §2.2）。

## 1. 威胁模型

### 资产

| 资产 | 泄露/破坏的后果 |
|---|---|
| 工作区中的源代码与配置 | 信息泄露、被篡改 |
| 凭据（API key、`.env`、SSH 私钥等） | 账号被冒用、横向移动 |
| 宿主文件系统与进程 | 越界读取、任意命令执行 |
| 审批决定与审计事件 | 授权被伪造或无法追溯 |
| 运行结果与工具输出 | 被篡改、被注入指令 |

### 信任边界

```text
[不可信] 模型输出（工具名、参数、计划）
[不可信] 工具输出（文件内容、命令输出、网页文本）
[不可信] 仓库/工作区内容（可能含 prompt injection）
        │  只能作为数据，不得自动提升为指令
────────┼─────────────────────────────────────────────
[受信]  运行时代码（domain / application / infrastructure）
[受信]  用户本人（CLI 交互、审批）
[受信]  运行时配置与凭据（环境变量注入）
```

- **模型是不可信决策者**：它提出的每个工具调用都必须经过 schema 校验、Policy 与（需要时）人工审批。
- **工具输出是不可信数据**：文件内容、命令输出不会自动变成系统指令；Policy 只看程序化规则与用户授权。
- 审批人（用户）是唯一能授予 Medium 操作许可的主体；但**授权不能突破硬边界**。

### 不在范围内

- 敌对用户共享同一进程/同一终端；对本地运行时本身的攻击（M2 无多用户隔离）。
- 容器逃逸、内核漏洞、供应链攻击（M6 前不做容器沙箱）。
- 通过网络暴露服务（M2 没有 HTTP API）。

## 2. 已落地的控制

### 2.1 默认最小权限

- 工具注册即声明 `risk`（low/medium/high/critical）与 `side_effect`
  （none/local_write/external_write）；Policy 默认拒绝未分类与未知工具。
- 固定判定顺序（ADR-0006 §6）：

  ```text
  1. HIGH / CRITICAL      → deny（授权也不能覆盖）
  2. external_write       → deny
  3. MEDIUM / local_write → 有匹配授权 -> allow；在配置预批准清单 -> allow；否则 require_approval
  4. LOW 且无副作用        → allow
  ```

- 没有审批人时，需要审批的调用一律 fail-closed（`reason=no_approver`）。
- 中风险工具只有在"有审批人"或"被配置预批准"时才注册给模型。

### 2.2 审批协议（ADR-0006）

- 授权绑定 `run_id + tool_call_id + args_digest`（+ `scope`），参数变化或跨 run 自动失效。
- 授权只对一次调用有效（`scope="once"`）。
- 审批等待默认上限 300s（`[policy] approval_timeout_seconds`）；超时、审批人异常都按拒绝处理。
- 审批事件（`tool.approval_requested/approved/denied`）只记录 `digest_prefix` 与工具名，
  **不记录参数原文**。
- CLI 交互审批先打印提示（工具名、风险、副作用、参数预览）再读输入，默认 `N`；
  只有 `y`/`yes` 放行；`--no-approval` 使用一律拒绝的实现。

### 2.3 文件系统

- 读根在 `realpath` 解析后校验，拒绝 `..`、绝对路径越界、指向根外的符号链接、
  以及前缀陷阱（`/work` 与 `/work-evil`）。
- 敏感文件默认拒绝：`.env`、`*.pem`、`*.key`、`id_rsa*` 等常见凭据位置；
  显式放行 `.env.example` / `.sample` / `.template`。
- 输出按字节上限截断并标记 `truncated=true`，不把无界输出塞进上下文。

### 2.4 命令执行（`run_command`）

- 仅接受参数数组，**无 shell**；`;`、`|`、`$()` 只是普通字符（源码用 AST 测试守卫）。
- 默认白名单 `ls/cat/head/tail/wc`；解释器（`python3`、`pytest`）默认不在名单内，需显式配置。
- 工作区为 cwd；参数拒绝绝对路径、`..` 段与 NUL 字符。
- 只继承白名单环境变量（`PATH`/`HOME`/`LANG`/`LC_ALL`/`TERM`/`TMPDIR`），不泄漏完整 `os.environ`。
- 超时或任何提前退出（基类超时、`task.cancel`）都会 `killpg` 整个进程组，避免遗留孙进程。
- 有副作用的工具**绝不自动重试**；只有 `side_effect=none` 且 `error.retryable=true` 的失败才有限重试。

### 2.5 凭据与配置

- 密钥只从环境变量 `RAR_PROVIDER_API_KEY` 读取；配置文件里出现 `api_key` 直接报错。
- `SecretStr` 包装，`repr` 不泄漏明文。
- 配置文件未知字段、越界数值报错并指出字段，不静默取默认值。

### 2.6 沙箱

- 有 `Sandbox` 协议与 `probe()`；`[sandbox] required = true` 且探测结果为 False 时，
  装配阶段显式失败（`sandbox.required`），不会假装已隔离。
- `PolicyContext.sandbox_available` 使用真实探测值，目前默认恒为 False（未提供容器实现）。

### 2.7 可观测性与测试

- 事件前写意图、后写结果；追踪后端失败不影响业务结果（有专门测试）。
- 测试默认禁止网络（`socket.getaddrinfo` / `create_connection` 被替换），`@pytest.mark.network` 才豁免。
- 路径逃逸、符号链接、前缀陷阱、审批绕过、进程组清理均有回归测试（见 §4）。

## 3. 仍然存在的限制（必须如实告知）

| # | 限制 | 影响 | 计划 |
|---|---|---|---|
| 1 | **没有容器沙箱** | 只有文件系统根与参数守卫，不是强隔离 | M6 前按需接入容器适配器 |
| 2 | `run_command` 的参数守卫只能拒绝绝对路径与 `..` | 工作区内指向外部的**符号链接**仍可能被读到 | 容器/路径解析加强（后续里程碑） |
| 3 | 敏感文件规则固定在代码里 | 无法按项目增删 | 后续做成配置 |
| 4 | **审批只在进程内** | 进程退出即丢失审批与待办调用，不能恢复 | M4 进行中（T1–T2 完成，尚无 loop 持久化/恢复） |
| 5 | SQLite 持久化默认关闭 | 默认仍是内存 guard/无 persistence（兼容 M1–M3）；用 `[persistence] enabled=true` / `RAR_PERSISTENCE_ENABLED` / `rar ask --persist` 启用后可跨进程恢复 | M4 已关闭，保持 opt-in |
| 6 | 流式未实现 | `stream()` 抛 `NotImplementedError` | 后续 ADR |
| 7 | M3 已实现预算/裁剪/确定性摘要；模型总结式压缩与确定性裁剪阶段未实现 | 预算不足时走降级或显式失败 | ADR-0007 已知限制（后续） |
| 8 | 单进程、单活跃 run | 同一会话第二个 run 直接拒绝 | 设计如此（ADR-0004） |
| 9 | 交互审批的预览会显示参数摘要（≤500 字符） | 终端被旁人看到时会暴露部分参数 | 用户不要在共享屏幕时审批敏感操作 |
| 10 | 模型输出的工具调用依赖工具自身校验 | 若新增工具不遵守 `DeclaredTool` 约定会失去统一保护 | 约定 + 评审 |
| 11 | 没有审批"记住本次运行内允许" | 同一工具重复调用会反复询问 | 后续（scope 预留） |
| 12 | `tool_call.call_id` 为全局主键 | 同一个 SQLite 库不同 run 复用同一 call_id 会冲突（ARGS/run 不一致错误）；需调用方保证 call_id 全局唯一 | 后续迁移为 `(run_id, call_id)` 复合键 |

## 4. 安全回归测试索引

| 主题 | 文件 |
|---|---|
| 路径作用域：`..`、绝对路径、符号链接、前缀陷阱 | `tests/integration/test_fs_scope.py` |
| 工具注册表策略门控、未知工具 | `tests/unit/test_tool_registry.py` |
| 策略判定顺序、授权绑定、硬拒绝不可覆盖 | `tests/unit/test_policy_static_risk.py` |
| 审批流程：批准/拒绝/超时/异常/取消/多调用 | `tests/unit/test_approval_flow.py` |
| CLI 交互审批、默认拒绝、`--no-approval` | `tests/unit/test_approvers.py`、`tests/e2e/test_cli.py` |
| 命令白名单、无 shell、参数守卫、进程组清理（含外部取消） | `tests/integration/test_command.py` |
| 工具超时、有限重试、取消传播 | `tests/unit/test_tool_governance.py` |
| 沙箱探测与显式失败 | `tests/unit/test_sandbox.py` |
| 审批前/中/后故障注入 | `tests/failure_injection/test_approval_faults.py` |

运行：

```bash
uv run pytest tests/integration/test_fs_scope.py tests/integration/test_command.py
uv run pytest tests/failure_injection
```

## 5. SQLite 持久化文件（M4，T1–T2 已交付；运行时接入从 T3 开始）

- 数据库默认路径 `.runtime/state.db`（`.runtime/` 已 gitignore）。**会话消息与事件内容为明文**，
  不要把数据库文件提交到仓库或发到公开地方；部署时用文件权限（建议 `0600`）和目录权限保护。
- 迁移只向前；迁移前先备份。备份时请停止写入，或使用 SQLite backup API；若直接复制文件，
  必须同时处理 `-wal` / `-shm`（WAL 模式下未 checkpoint 的数据在 `-wal` 中）。
- 打开时如果数据库 `schema_migrations` 版本高于当前代码支持版本，抛 `SchemaVersionError`
  并拒绝加载，不要用更高版本的数据库驱动旧代码。
- 已交付 schema/迁移执行器、`SqlitePersistence`、`SqliteConversationGuard`、loop checkpoint、resume 与脱敏查看器；
  `rar runs list/show` 只读查看运行记录。

### 脱敏与查看器（M4-T7）

- 事件 attributes 在 `AgentService` 的实时 sink、`RedactingEventSink` 以及 SQLite 写入边界都会
  经 `redact_event()`：敏感 key（api_key/password/token/authorization 等）替换 `[REDACTED]`；
  `sk-`、`ghp_`、`Bearer ...`、`key=value` 模式替换；字符串截断到默认 500 字符。
- `rar runs list` / `rar runs show` 只读 SQLite；`--json` 输出同一数据模型。**数据库文件仍是明文**
  （会话消息为恢复所必需），请限制文件权限并保护备份；事件脱敏不是磁盘加密。

### Coding 写工具（M5，ADR-0009）

- `apply_patch`/`run_tests` 均为 `MEDIUM`/`LOCAL_WRITE`，默认走审批；只有预批准配置或审批人存在时
  才注册；plan 模式（`ask --plan`）仅暴露只读工具。
- `apply_patch` 拒绝 `..`/绝对路径/符号链接逃逸/敏感文件/`.git`/`.runtime`，补丁 context 必须精确匹配；
  运行前已有 git 未提交改动的路径与运行中被外部改动的文件都拒绝覆盖；写入失败回滚已写文件。
- `run_tests` 复用 `RunCommandTool` 的无 shell、参数数组、进程组清理、环境白名单与输出上限；
  它会执行仓库里的测试代码（与 run_command 同一信任边界），不是容器沙箱。
- Git 状态保护依赖本机 git；非 git fixture 用基线哈希；不防同进程恶意代码绕过工具直接写。
- 仍无自动回滚/自动 commit；unified diff 不支持删除/重命名/二进制；Coding benchmark 为 FakeProvider 离线重放。

### Skills 信任边界（M6，ADR-0010）

- Skills 只是只读 markdown 指令；默认 `[skills] enabled=false`，且只有 `trusted` 显式列名的技能内容会注入上下文；未信任的技能不加载。
- 拒绝符号链接、越界目录、非 UTF-8、非法 frontmatter 与超限文件。技能内容不能执行代码；仍视为操作者信任的说明，不覆盖工具输出不可信原则。
