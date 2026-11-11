# Agent Instructions

本文件约束所有在本书库工作的 AI Coding Agent 与贡献者。冲突时以工程规范为准。

## Source of truth

阅读顺序（不可跳过上游）：

1. `docs/engineering-spec.md` —— 需求、契约与验收的单一事实源。
2. `docs/adr/*.md` —— 对规范的补充与解释；改变核心契约前必须先写 ADR。
3. `docs/plan.md` —— 当前里程碑、工单与范围承诺。
4. 当前工单。

## Commands

> 下列命令在 T1（仓库脚手架）完成后生效；在 T1 完成前请不要声称它们已通过。

- Install: `uv sync --all-extras --dev`
- Lint: `uv run ruff check .`
- Format check: `uv run ruff format --check .`
- Type check: `uv run mypy src tests`
- Test: `uv run pytest`
- Fast test loop: `uv run pytest -q -m "not integration"`

## Rules

- 开工前先 `git status`，识别并保留用户已有改动；不执行破坏性 Git 操作。
- Provider 专有类型只允许出现在 `src/reliable_agent/infrastructure/providers/`。
- 任何工具调用都不得绕过 Policy；`ToolRegistry.invoke` 是唯一执行入口。
- 修改文件优先走可审查 patch；大批量覆盖与删除需显式说明。
- 修复缺陷必须附回归测试。
- 未实际运行的测试不得声称通过；未验证项必须在汇报中列出。
- 改变核心契约、安全边界或 resume 语义前，先写 ADR 并更新 `docs/plan.md`。
- `domain/` 不得 import `application/`、`infrastructure/`、`interfaces/`。
- 不在日志、事件、checkpoint 或提交中包含密钥与完整环境变量。

## Output format（工单收尾）

1. 实现摘要
2. 关键设计选择与理由
3. 变更文件
4. 实际执行的验证及结果（贴命令与结论）
5. 未验证项、风险与后续工作
