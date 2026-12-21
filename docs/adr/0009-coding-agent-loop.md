# ADR-0009：Coding Agent 最小闭环（M5）

- 状态：Accepted
- 日期：2026-12-21
- 关联：规范 §13 M5、ADR-0001（分层/工具）、0006（审批）、0008（持久化/resume）
- 范围：补丁工具、测试反馈、plan/execute 模式、Git 状态保护、小型 coding benchmark

## 背景

M1–M4 提供了只读工具（`read_file` / `search_text`）、受限 `run_command`、审批、上下文压缩与
持久化恢复，但 Agent 还不能安全地修改仓库并验证修改。M5 是在**不改变核心循环**的前提下
增加应用层的写工具与测试闭环。

## 决策

### 1. 工具面（新增两个）

| 工具 | 参数 | risk / side_effect | 行为 |
|---|---|---|---|
| `apply_patch` | `patch: str`（unified diff 文本） | `MEDIUM` / `LOCAL_WRITE` | 解析 `---`/`+++`/`@@`，在内存算出每个文件的新内容；全部校验通过后原子写入（临时文件 + `os.replace`，失败回滚已写文件）。支持修改与新建（`--- /dev/null`）；拒绝二进制、rename、删除与 `.git`/`.runtime`/凭据类路径 |
| `run_tests` | `targets: list[str] = []`，`timeout_seconds: float \| None` | `MEDIUM` / `LOCAL_WRITE` | 以 `[coding] test_command`（默认 `[sys.executable, "-m", "pytest", "-q"]`）加相对 targets 运行测试；复用 `RunCommandTool` 的无 shell、进程组清理、输出裁剪与环境白名单。非零退出返回 `execution_failed`，details 含 `exit_code` 与输出，让模型看到失败证据 |

两者均通过 `Policy` 与 `ToolRegistry.invoke`：默认没有审批人且未预批准时被策略拒绝/不注册
（与 `run_command` 相同）；benchmark 用例可显式预批准这两个 tool（仅限隔离 fixture）。

### 2. WorkspaceGuard 与 Git 状态保护

`infrastructure/tools/workspace.py` 的 `WorkspaceGuard` 在每个 `AgentService.ask/resume` 开始时
`reset()` 捕获初始快照（排除 `.git`、`.runtime`、缓存目录）：

- **用户已有改动保护**：若 workspace 是 git 仓库，记录 `git status --porcelain` 中已有改动/未跟踪
  的路径；运行期间 `apply_patch` 拒绝修改这些路径（`permission_denied`，details reason=
  `preexisting_worktree_changes`）。非 git fixture 仍由基线哈希保护。
- **运行中漂移保护**：`apply_patch` 写入前校验当前文件内容哈希 == guard 记录的基线；不一致
  拒绝覆盖（`changed_during_run`）。写入成功后 guard 更新该路径基线。
- **范围**：目标路径 resolve 后必须在 `ToolContext.write_roots` 内、不能是符号链接逃逸、
  不允许 `..`/绝对路径；拒绝 `.git` 与凭据文件（复用路径模块的敏感 glob）。
- **真实 diff**：`WorkspaceGuard.unified_diff()` 比较初始快照与当前文本文件，生成 unified diff；
  由 `AgentService.last_workspace_diff()` 提供，CLI 在完成声明后打印，benchmark 报告包含 diff。
- **计划模式**：`[coding] mode = "execute"`（默认）或 `"plan"`（CLI `ask --plan` 覆盖）。plan 模式
  只注册只读工具（`read_file` / `search_text`），不注册 `apply_patch` / `run_tests` /
  `run_command`，模型只能读取并给出计划；这是操作者选择，不是审批替代。

### 3. 测试反馈与有限修复

`run_tests` 的失败结果是普通工具结果（不抛异常到循环）：模型看到退出码与输出后可在下一步调用
`apply_patch` 修复，再运行测试。修复循环**复用现有 `RunLimits`**（`max_steps`、`deadline_seconds`、
`max_tool_calls`）和 `ContextEngine` 预算；预算耗尽时返回 `LIMIT_REACHED`，工具消息/事件保留最后
的测试失败证据。不引入独立监督器或新的终止原因；不自动无限重试（`run_tests` 是 LOCAL_WRITE，
`DeclaredTool` 不自动重试，失败由模型显式重跑）。

### 4. Coding benchmark

- fixture `examples/coding_repo/`：一个小 Python 包 + pytest 测试（无网络、确定性）。
- 三类任务：`m5_bug_fix`（修缺陷）、`m5_small_feature`（小功能）、`m5_refactor`（等价重构）；
  script 用 `read_file` → `apply_patch` → `run_tests` → 文本答案（FakeProvider 离线重放）。
- 新断言 `file_contains`（读最终工作区文件内容）；沿用 `tool_names` / `tool_output_contains` /
  `answer_contains` 验证测试真的通过。BenchCase 增加 `allowed_medium_tools`（仅 benchmark 作用域
  内预批准）与报告中 `workspace_diff` 字段。CLI 不因 benchmark 的预批准改变默认策略。

### 5. 配置

```toml
[coding]
mode = "execute"                 # "plan" 只注册只读工具
test_command = ["python3", "-m", "pytest", "-q"]
```

环境变量：`RAR_CODING_MODE`（`execute`/`plan`）；`[coding] test_command` 可用配置文件设置。
CLI `rar ask --plan` 等价于 mode=plan。

## 后果 / 已知限制

- 无自动回滚/自动 git commit；patch 应用后测试失败，修复由模型在步骤预算内完成，失败证据保留。
- unified diff 解析器只支持普通文本文件的修改与新建，不支持二进制/重命名/子模块/删除。
- `run_tests` 会执行仓库里的测试代码（与 `run_command` 同类信任边界），默认需审批/预批准；
  仍未提供容器级沙箱（沿用 M2 限制）。
- `WorkspaceGuard` 的 git 检测依赖本机 `git`；非 git 工作区靠基线哈希与路径/符号链接约束，
  不是强隔离；不防止同进程恶意代码绕过工具直接写文件。
- 仍未接入真实模型 smoke（无密钥），benchmark 用 FakeProvider 确定性重放。

## 验证计划

`tests/unit/test_workspace_guard.py`、`test_apply_patch_tool.py`、`test_run_tests_tool.py`、
`test_coding_mode.py`；`tests/e2e/test_coding_flow.py`（FakeProvider + workspace fixture）；
benchmark 三个 case 通过；`tests/unit/test_benchmarks.py` 增补 diff/file_contains 断言。
