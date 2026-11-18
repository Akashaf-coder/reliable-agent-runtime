# ADR-0006：审批协议（M2）

- 状态：Accepted
- 日期：2026-11-16
- 决策者：项目维护者
- 关联工单：M2-T1…T7（见 `docs/plan.md` §4.1）
- 关联章节：规范 §6.2、§6.6、§8.1、§10.1；ADR-0001（字段只增不减）、ADR-0002 §4（审批时序）、ADR-0004 §2（并发语义）
- 关系：**修订 ADR-0004 §2 中 `steer` 的时间点**——从 M2 推迟到 M3

## 背景

M1 的策略是静态的：`StaticRiskPolicy` 只按声明的风险分层，Medium 要么被
`[policy] allowed_medium_tools` 这个配置通道放行，要么 fail-closed。
配置通道能跑通 `run_command`，但它**不是审批**：没有人看到具体参数，没有"这一次"的授权，
也没有任何可以审计的决定记录。

规范 §6.6 要求用户批准绑定 `run_id + tool_call_id + 参数摘要 + 作用域`，参数改变后批准失效；
§8.1 要求 Medium "按项目配置允许或审批"。M2 要把后者做成真的。

写这个 ADR 是因为有四个问题必须先定，否则实现会各写一套：

1. **审批挂在哪个边界**：让 `Policy` 自己 await 用户，还是在循环里单独一段？
2. **没有持久化时"挂起"意味着什么**：M2 不写数据库，进程退出后审批必然丢失——这件事必须说清楚，
   而不是假装能恢复。
3. **审批如何绑定调用**：批准之后模型换了参数怎么办？
4. **哪些决定不能被审批覆盖**：如果用户对 Critical 操作点了"同意"，系统是否照做？

## 决策驱动因素

- 规范 §6.6：Policy 只决策，不执行、不阻塞在 UI 上。
- 规范 §8.1：High/Critical 是"必须审批"与"默认拒绝"，二者的边界不能靠用户点击突破。
- 规范 §6.8：审计事件不得记录完整参数（可能含路径、密钥片段），只记摘要。
- M1 已定：`ToolContext` / `PolicyContext` / `Approval` 类型存在，字段只增不减。

## 候选方案

### 方案 A：审批写进 Policy

`Policy.evaluate()` 内部 await 用户输入，返回 allow/deny。

- 优点：调用方无感，注册表不用改。
- 缺点：政策层变成阻塞 UI 的地方，违反 §6.6；无法在审批前后写事件；
  也无法表达"运行进入等待审批状态"。

### 方案 B：审批是循环里的独立阶段

`Policy` 只返回 `require_approval`；循环负责请求人工确认、写事件、推进状态，
然后把授权记录通过 `ToolContext.approvals` 交给策略复核。

- 优点：职责清晰；审批前后都有事件；状态机真实反映"在等人"；授权可审计。
- 缺点：循环变复杂，多一个 `ApprovalProvider` 依赖。

### 方案 C：审批做成工具装饰器

执行层包一层 wrapper，被拒就返回 denied。

- 优点：对循环透明。
- 缺点：状态机看不到等待；事件里看不出"是谁拒绝的"；与 §6.2"等待审批不是失败"冲突。

## 决策

采用**方案 B**。

### 1. 三段式流程

```text
Policy.evaluate()  ──allow──────────────▶ ToolRegistry.invoke()
        │
        ├──deny─────────────────────────▶ ToolResult(denied, permission_denied)
        │
        └──require_approval
                │
                ├─ state.wait_for_approval(approval_id)
                ├─ emit tool.approval_requested（只记 args_digest）
                ├─ await ApprovalProvider.request(ApprovalRequest)   # 有超时、可取消
                ├─ APPROVED → 构造 Approval，state.resolve_approval()
                │            emit tool.approved
                │            invoke（PolicyContext.grants 含这条授权）
                └─ DENIED / TIMEOUT → state.resolve_approval()
                                     emit tool.denied
                                     ToolResult(denied, permission_denied)
```

被拒不是失败：循环继续，模型收到结构化的拒绝结果，可以换一种做法。

### 2. `ApprovalProvider` 是注入的接口

```python
class ApprovalDecision(StrEnum):
    APPROVED = "approved"
    DENIED = "denied"

class ApprovalProvider(Protocol):
    async def request(self, request: ApprovalRequest) -> ApprovalDecision: ...
```

M2 提供三个实现：

| 实现 | 用途 |
|---|---|
| `InteractiveApprover` | CLI：展示工具名、风险、参数摘要，等 `y/N` |
| `ScriptedApprover` | 测试：按预设序列批准/拒绝，并可注入超时 |
| `DenyAllApprover` | 非交互环境（CI、`--no-approval`）的默认值：一律拒绝 |

**默认是拒绝**：没有显式提供 approver 时，`require_approval` 直接转成 denied，
而不是静默放行。

### 3. 授权绑定与失效

```python
@dataclass(frozen=True)
class Approval:
    approval_id: str
    run_id: str
    tool_call_id: str
    args_digest: str     # canonical JSON 的 sha256，M1 已有实现
    scope: str           # M2 只有 "once"
    granted_at: str
```

- `PolicyContext.has_grant_for(call_id)` 同时比对 `tool_call_id` 与 `args_digest`。
  模型在后续轮次里改了参数 → 摘要变化 → 旧授权不匹配 → 重新走审批。
- 授权只对**一次调用**有效；`scope` 字段留给 M3 的"本次运行内对该工具一直允许"。
- `ToolContext` 增加 `approvals: tuple[Approval, ...] = ()`，由循环填入；
  注册表把它透传进 `PolicyContext`（field 只增不减，符合 ADR-0001）。

### 4. 状态与事件

- 每次等待审批执行 `state.wait_for_approval(approval_id)`，收到决定后
  `resolve_approval()` 回到 `RUNNING`。
- 事件：`tool.approval_requested` / `tool.approved` / `tool.denied`，
  均带 `tool_call_id`、`approval_id`；**不记录参数原文，只记录 `args_digest` 前 12 位**。
- 一次 assistant 消息里有多个待审批调用时**逐个串行**审批：一次一个人工决定，
  不会把三个对话框同时弹出来。

### 5. 超时与取消

- `[policy] approval_timeout_seconds`（默认 300）控制单次等待上限；
  超时按**拒绝**处理，`error.details` 标 `reason="approval_timeout"`。
- 等待期间响应 `CancelToken`：取消 → 该调用得到 `status=cancelled`，
  运行按既有规则落 `CANCELLED`（ADR-0005）。
- 等待期间不计入 `max_steps`（没有发生模型调用），但**计入 deadline**。

### 6. 硬拒绝不可被审批覆盖

`StaticRiskPolicy` 的判定顺序固定为：

```text
1. HIGH / CRITICAL        → deny（不进审批）
2. external_write         → deny（不进审批）
3. MEDIUM 或 local_write  → 有匹配授权则 allow，否则 require_approval
4. LOW 且无副作用          → allow
```

"用户点了同意"不能突破第 1、2 条，也不能突破未来的沙箱/平台限制（规范 §6.6）。

M2-T2 落地时补记：M1 的 `[policy] allowed_medium_tools` 配置通道**位于第 3 段的
"预批准"位置**（3b），排在硬拒绝之后、逐次审批之前。它与人工授权的区别是决策粒度：
预批准对工具持续有效，人工授权只对一次调用且绑定参数摘要。两者都不能突破第 1、2 条。

### 7. M2 不支持跨进程恢复（明确声明）

M2 没有持久化。等待审批时进程退出，授权记录与待办调用全部丢失，**无法恢复**。
这一限制必须出现在 CLI 帮助与 `docs/security.md` 中，不能只写在 ADR 里。
M4 把审批落库后，`unknown_outcome` 与"恢复后仍需人工确认"的路径才成立（ADR-0002 §5）。

### 8. `steer` 推迟

ADR-0004 §2 曾把"用户追加输入"的处置定为 M2 的 `steer`。M2 的范围已经包含审批、
超时、重试与故障注入，再叠加"向运行中的 turn 注入消息"会让状态机同时承担两种中断语义。
决定：**M2 仍是 fail-closed（第二个 run 请求直接拒绝），`steer` 推迟到 M3**，
届时与上下文重排一起设计。

## 后果

- 正面：审批可审计、可测试、可替换；硬拒绝边界清晰；拒绝路径不中断循环；
  授权与参数摘要绑定，模型改参即失效。
- 负面/风险：
  - 循环多了一个依赖与一段状态迁移，`WAITING_APPROVAL` 会被频繁进出；
  - 交互式审批天然阻塞，脚本/CI 必须显式选择 `DenyAllApprover`，否则任何 Medium 工具都不可用；
  - 进程内挂起意味着"人离开一会儿"就可能撞上 deadline。
- 迁移与回滚：M2 的 `[policy] allowed_medium_tools` 通道保留为"预批准"，
  但语义降级为"等价于一次永久批准"，且必须在文档里标注，避免与真审批混淆。

## 验证计划

| 层 | 测试 | 断言 |
|---|---|---|
| 单元 | 策略：MEDIUM 无授权 → require_approval；有匹配授权 → allow | 决策与原因码 |
| 单元 | 授权绑定：换 `tool_call_id` 或改参数摘要 → `has_grant_for` 为 False | 批准失效 |
| 单元 | 硬拒绝：HIGH/CRITICAL/external_write 即使带授权也 deny | 不可覆盖 |
| 单元 | 循环：批准后调用一次；拒绝后得到 denied 且继续 | 调用次数、事件顺序 |
| 单元 | 循环：等待超时 → denied（reason=approval_timeout） | 错误码与详情 |
| 单元 | 取消：等待中触发 CancelToken → cancelled 且租约释放 | 状态与 guard |
| 集成 | CLI 交互：输入 `y` 执行、`n` 拒绝、空输入按拒绝 | 退出码与输出 |
| 安全回归 | 无 approver（DenyAllApprover）+ 仅有 Medium 工具 | 永不执行 |
| 安全回归 | 审批事件中不出现参数原文 | 事件 attributes 只含摘要 |
