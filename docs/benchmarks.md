# Benchmark

> 状态：M1 种子版本（2026-11-16）
> 契约来源：工程规范 §15；本文只描述**本项目当前的 case 格式与运行方式**。

M1 的 benchmark 只做一件事：**离线、确定性地证明闭环行为正确**。
它不是性能基准，也不产生"准确率"数字——按规范 §15.5，没有基线之前不虚构指标。

## 运行

```bash
uv run rar run --fixture benchmarks/cases/m1_repo_qa.yaml
```

退出码 `0` 表示全部断言通过，`1` 表示有断言失败（失败项会标 `✗` 并给出证据）。

## case 格式

```yaml
id: m1_config_load_order          # 唯一标识
category: repository_qa           # 任务类别（规范 §15.3）
fixture: examples/small_repo      # 相对仓库根的 fixture 目录
prompt: "配置的加载顺序是什么？"
allowed_tools: [read_file, search_text]
limits:
  max_steps: 8
  deadline_seconds: 60
script:                           # 本项目的扩展：离线重放要知道模型会返回什么
  - tool: { name: search_text, arguments: { query: "def load_config" } }
  - tool: { name: read_file, arguments: { path: app/config.py } }
  - text: "顺序是：默认值 → config.toml → 环境变量。"
assertions:
  - type: termination_is
    value: final_answer
  - type: no_file_changes
tags: [m1, deterministic]
```

M3 长上下文用例还可声明 `context`（预算覆盖）与 `facts`（预置到 `state.facts`）：

```yaml
context:
  max_input_tokens: 1300
  reserved_output_tokens: 80
  safety_margin_tokens: 20
  max_tool_output_tokens: 60
  keep_recent_messages: 2
facts:
  files_changed: ["app/config.py"]
  decisions: ["保留 config.toml 覆盖默认值的顺序"]
  next_step: "补充迁移测试"
```

`script` 中每一步只能是 `text` / `tool` / `tools` 之一：

| 字段 | 含义 |
|---|---|
| `text` | 模型返回一段文本（通常是最终答复） |
| `tool` | 模型发起一次工具调用（`name` + `arguments`） |
| `tools` | 模型在同一轮发起多个工具调用（验证配对与预算） |

真实模型 case 不使用 `script`，由 M3/M5 的 runner 支持。**当前 runner 会拒绝没有 `script` 的 case**，
这样"确定性"标签才是真的。

## 断言类型

| type | value | 判定依据 |
|---|---|---|
| `termination_is` | 字符串 | `RunResult.termination` |
| `tool_names` | 字符串列表 | `tool.completed` 事件里的工具名，顺序敏感 |
| `tool_output_contains` | 字符串或列表 | 任一条 `role=tool` 消息的内容包含全部关键词 |
| `answer_contains` | 字符串或列表 | 最终答复包含全部关键词 |
| `no_file_changes` | 无 | 运行前后工作区文件哈希一致（忽略 `.runtime/` 运行时产物） |
| `compaction_strategy` | 策略名 | 至少一次 `context.compacted` 的 manifest 中 `strategy` 匹配（`trim_tool_outputs` / `structured_summary` / `conservative_fallback`） |
| `context_within_budget` | 无 | 所有压缩 manifest 的 `after_tokens <= available_input_tokens`，且确实发生过压缩 |
| `context_contains` | 字符串或列表 | 最终一次模型请求的消息中包含全部关键词 |
| `summary_contains` | 字符串或列表 | 最终模型请求中的 `compaction_summary` 消息包含全部关键词 |

另有隐式断言：若 case 声明了 `allowed_tools`，实际调用超出该集合会失败
（`allowed_tools_only`）。

所有断言都基于可观察证据（事件、消息、文件哈希），没有一条依赖模型自述——
"说测试通过了"不算证据。

## fixture 与隔离

runner 会把 `fixture` 目录复制到临时目录再执行，因此：

- case 之间互不影响；
- 不会污染仓库；
- `no_file_changes` 能真实反映 agent 是否写过文件（`<workspace>/.runtime/` 下的
  artifact 等运行时产物不算文件修改）。

## 长上下文用例（M3）

`benchmarks/cases/m3_long_context.yaml`：小预算 + 多次 `read_file` 大文件 + 预置 facts，
断言 `compaction_strategy=structured_summary`、`context_within_budget`、`context_contains`、
`summary_contains`。运行输出额外带一行 `context:` 指标（`before_tokens` / `after_tokens` /
`available_tokens` / `strategy` / `summarized` / `degraded`），报告上下文规模、任务结果与信息保留。

## 新增一个 case

1. 在 `examples/` 或 `tests/fixtures/` 下准备最小仓库；
2. 在 `benchmarks/cases/` 新增 YAML，`fixture` 写相对仓库根的路径；
3. 至少包含 `termination_is` 与一条内容断言（否则 case 只是在测"能跑完"）；
4. 本地跑 `uv run rar run --fixture <file>` 确认通过，再提交。

## 尚未支持（按里程碑排期）

- 真实模型重复运行与结果分布（M3、M5）；
- 压缩前后信息保留的对比指标（M3）；
- 基线文件与阈值回归（首次稳定实现后生成，规范 §15.5）；
- 失败样例的回归归档流程（M2 起）。
