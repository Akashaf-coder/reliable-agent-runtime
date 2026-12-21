# Reliable Agent Runtime 0.6.0 — 发布与复现

- 状态：M1–M6 全部开发计划完成（2026-12-21）
- 规范：`docs/engineering-spec.md` v0.7；ADR 0001–0010
- 范围：M1 最小可运行 Runtime、M2 可靠工具执行与审批、M3 上下文压缩、M4 SQLite 持久化/resume/可观测性、M5 最小 Coding Agent 闭环、M6 Skills 信任边界

## 干净环境复现

需要 Python 3.13 + [uv](https://docs.astral.sh/uv/)（无需真实模型密钥即可跑离线 benchmark）。

```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
uv run pytest -q

# 确定性离线 benchmark（不需要网络/密钥）
uv run rar run --fixture benchmarks/cases/m1_repo_qa.yaml
uv run rar run --fixture benchmarks/cases/m3_long_context.yaml
uv run rar run --fixture benchmarks/cases/m5_bug_fix_add.yaml
uv run rar run --fixture benchmarks/cases/m5_small_feature_slugify.yaml
uv run rar run --fixture benchmarks/cases/m5_refactor_summarize.yaml
```

真实模型（需要环境变量 `RAR_PROVIDER_API_KEY`，不在仓库/配置文件中）：

```bash
uv run rar ask "解释仓库结构" -w examples/small_repo
uv run rar ask "修复 calc.py 的 add 并运行 tests/test_add.py" -w examples/coding_repo --plan  # 只读计划模式
uv run rar ask "修复 calc.py 并运行测试" -w examples/coding_repo --persist  # 写工具走交互审批
uv run rar resume <conversation_id> -w examples/coding_repo  # 恢复未结束 run；未知副作用退出码 2
uv run rar runs list -w <workspace> [--json]
uv run rar runs show <conversation_or_run> -w <workspace> [--json]
```

**真实模型 smoke 未在 CI 执行**（无密钥）：CI 使用确定性的 FakeProvider benchmark 与单元/集成/故障注入测试。
Skills 示例：`examples/skills/release-notes/SKILL.md`；要启用请设置 `[skills] enabled=true`、
`trusted=["release-notes"]`（或 `RAR_SKILLS_ENABLED=true`）。

## 验收证据摘要

| 里程碑 | 关键证据 |
|---|---|
| M1 | 单元/契约/集成/e2e 测试；`rar run --fixture m1_repo_qa.yaml` |
| M2 | 审批/工具治理/沙箱测试 + `tests/failure_injection/test_approval_faults.py` |
| M3 | 上下文压缩/摘要/长上下文 benchmark（`m3_long_context_retention`） |
| M4 | SQLite/租约/claim/resume/脱敏/查看器、`test_crash_faults.py` 9 条崩溃点、规范 v0.5 |
| M5 | `apply_patch`/`run_tests`/WorkspaceGuard/plan 模式；三个 coding benchmark（bug fix/small feature/refactor） |
| M6 | `test_skills.py` 10 条（加载/版本/sha256/信任边界/动态注入）；规范 v0.7 |

最终门禁：771 passed；ruff check / ruff format --check / mypy src tests 全绿；CI 最近一次 push 运行成功。

## 已知限制（诚实声明）

- 默认 SQLite 持久化关闭（`[persistence] enabled=true` / `rar ask --persist` 启用）；`tool_call.call_id` 为全局主键（跨 run 复用需唯一）。
- 未知副作用只做停止/标记（`WAITING_APPROVAL`），无人工解除或自动补偿命令。
- 无容器沙箱；`run_command`/`run_tests` 执行仓库代码属于同一信任边界；符号链接路径限制为尽力而为。
- `apply_patch` 不支持删除/重命名/二进制；无自动回滚或 git commit；resume 不持久化 workspace 基线。
- MCP、Subagent、FastAPI 服务不纳入本次 M6 最小范围（原 plan 约定只做 Skills）。
- 真实模型适配器未在 CI 做端点 smoke；流式仍未实现（ADR-0003）。
- SQLite 数据库文件含明文会话内容；事件属性脱敏是最好努力模式匹配，不是磁盘加密。

## 发布检查清单

- [x] 规范 v0.7 与 ADR 0001–0010 已提交
- [x] README、CHANGELOG、安全限制、benchmark 配置与 release 文档一致
- [x] 四个门禁（ruff/format/mypy/pytest）全绿
- [x] CI 绿（main）
- [x] 全部 milestone 与 stretch 最小范围关闭；MCP/Subagent/FastAPI 明确记录为非范围
- [ ] 真实模型 smoke（无密钥，未执行；需人工在具备凭据的环境运行）
