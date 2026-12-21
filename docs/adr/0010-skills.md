# ADR-0010：Skills 动态加载与信任边界（M6，最小范围）

- 状态：Accepted
- 日期：2026-12-21
- 范围：只实现 Skills；按 §4.5，MCP / Subagent / FastAPI 不纳入本次

## 决策

1. **技能是只读 markdown 指令包**，不含可执行脚本。目录为 `<workspace>/.skills/<name>/SKILL.md`；
   frontmatter 必填 `name`（小写 kebab-case，须与目录名一致）、`description`、`version`；其余为正文。
2. **信任边界**：`[skills] enabled` 默认 `false`；启用后仍需在 `[skills] trusted` 显式列名，
   只有已信任技能的内容会注入上下文（未信任技能即使存在也不注入，且不执行代码）。路径解析后必须在
   workspace 内的真实目录，拒绝符号链接、越界、非 UTF-8、超过大小上限与非法 frontmatter。
3. **动态加载**：`FileSkillLoader` 每次上下文构建时重新读取磁盘；`SkillsInstructionsLoader` 把已信任技能
   作为带 `## Skill: name@version` 头的说明追加到项目指令（与根 `AGENTS.md` 组合），记录 source（含版本）、
   sha256、size_bytes 到 `context` manifest 的 `project_instructions` 字段；核心 `AgentLoop` 不修改。
4. **配置**：`[skills] enabled = false`、`dir = ".skills"`、`trusted = []`、`max_bytes = 64000`；
   `RAR_SKILLS_ENABLED` 可启用。`AgentService` 装配 `SkillsInstructionsLoader`，默认关闭。
5. **信任限制**：技能内容是操作者信任的说明，仍不得覆盖工具输出不可信数据原则；untrusted 技能永不加载。
6. **发布**：最终规范 v0.7；README/CHANGELOG/`docs/release.md` 给出干净环境复现步骤、已知限制与 benchmark
   配置；MCP/subagent/FastAPI 留待以后按需求。

## 验证

`tests/unit/test_skills.py`：frontmatter/版本/哈希、加载排序、缺失目录、非法名称/字段/越界/符号链接/超大/
非 UTF-8、trusted 过滤与 AGENTS 组合、动态更新；`AgentService` 只在启用且信任时把技能文本放进模型请求。
