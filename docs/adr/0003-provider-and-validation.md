# ADR-0003：Provider 选型、校验栈、流式延后与 token 估算

- 状态：Accepted
- 日期：2026-11-11
- 决策者：项目维护者
- 关联工单：T1（校验栈）、T3、T5、T7（Provider 与工具 schema）、M3（token 估算）
- 关联章节：规范 §6.1、§7.1、§9.2、§11.1、§11.2

## 背景

规范 §11.1 要求"`Pydantic v2` 或 `jsonschema`：外部边界与工具参数校验（二选一并写 ADR）"，但未指明选哪个；§6.1 声明了 `stream()` 与强约束（流式须可归并成等价 `ModelResponse`），而 `ModelEvent` 从未定义；§9.2 要求可用保守估算，但未指定估算器。同时 M1 需要一个真实 Provider，规范只说"一个适配器"。

这三件事相互耦合：工具 schema 的来源方式决定了参数校验库，也决定了 OpenAI-compatible 的 `tools` 字段能否直接由其导出。

## 决策驱动因素

- 单一事实源：工具的"给模型看的 schema"与"运行时校验规则"若来自两处，必然漂移。
- M1 的复杂度预算：每增加一个前端/后端格式，就在最高风险模块（循环）之外增加一处失败点。
- 供应链与安装体积：核心层应尽量少的 C 扩展与重量级依赖（§11.2）。

## 候选方案

### Provider：A) OpenAI-compatible / B) Anthropic Messages API / C) 本地 Ollama

- A 优点：一套代码覆盖 OpenAI / DeepSeek / OpenRouter；`tools` + `tool_calls` 结构简单；httpx 直连即可，无需供应商 SDK。
- A 缺点：不同实现（尤其开源兼容层）对 `tool_call_id` 长度、并行工具调用、JSON Schema 支持度不一；需在适配器内做兼容修补。
- B 优点：契约清晰、`tool_use` 块语义严谨；缺点：与 A 的形态差异大，需第二套映射与契约用例，M1 成本翻倍。
- C 优点：零成本离线；缺点：工具调用质量不稳定，无法作为"真实接入"证据。

### 校验：A) Pydantic v2 单一来源 / B) jsonschema / C) 两者并存

- A 优点：一处定义即可导出 JSON Schema（`model_json_schema()`）并做参数校验；配置、持久化记录同栈；`extra="forbid"` 天然满足 `additionalProperties: false`。
- A 缺点：动态/远程工具（M6 的 MCP）只有 JSON Schema 没有 Pydantic 模型，届时需要一条兜底校验路径。
- B 优点：能直接吃任意 JSON Schema；缺点：配置与实体仍需另一套模型，等于引入两个栈。
- C 优点：覆盖最全；缺点：明确违反 §11.1 的"二选一"，并带来两套错误信息的归一化成本。

### 流式：A) M1–M2 延后 / B) M1 即实现

- A 优点：`ModelEvent` 归并等价性是一个独立的正确性问题，放在闭环打通后单独做更可控。
- A 缺点：CLI 首字延迟不可接受，演示观感较差。
- B 优点：观感好；缺点：M1 最高风险模块同时承担状态机与流式归并，违反"每次只引入一个变量"。

### token 估算：A) 启发式 / B) tiktoken

- A 优点：零依赖、跨模型统一口径，偏差方向明确（保守高估）。
- A 缺点：对不同供应商的实际分词偏差可达 ±30%。
- B 优点：对 OpenAI 系更接近真实；缺点：C 扩展、模型映射表更新、对非 OpenAI 模型仍然不准。

## 决策

1. **Provider：方案 A（OpenAI-compatible）**。仅使用 `httpx` + 手写请求/响应映射，不引入供应商 SDK。第二个适配器（Anthropic 或本地）留到 M2，用作"解耦成立"的验证手段，而不是 M1 交付物。
2. **校验：方案 A（Pydantic v2 单一来源）**。每个工具声明一个 `Args` 模型（`extra="forbid"`），`input_schema` 由 `model_json_schema()` 导出；配置、持久化记录同样使用 Pydantic v2。M1 约定**工具参数不嵌套**（无 `$defs`/`$ref`），以保证导出的 schema 对所有兼容供应商安全。M6 引入 MCP 时，为纯 JSON Schema 工具增加兜底校验路径，并先写新 ADR。
3. **类型检查：mypy**，`strict = true`；对第三方无类型桩的调用使用显式 `# type: ignore[code]` 并注明原因。
4. **流式：M1–M2 不实现**。`ModelProvider.stream()` 保留在 Protocol 中，所有实现对未开启流式时调用抛 `NotImplementedError`，并在 `docs/` 记录；实现流式时新增 ADR-0004，并先定义 `ModelEvent` 与"归并等价"的契约测试。
5. **token 估算：方案 A（启发式）**。默认实现 `heuristic-v1`：

```text
estimated = ceil(ascii_chars / 4 + cjk_chars / 1.5) + per_message_overhead(4)
```

所有 `PreparedContext.manifest` 必须记 `{"estimator": "heuristic-v1", "is_estimate": true}`。M3 若基准显示偏差影响压缩决策，再评估切换 tiktoken 并写新 ADR。

6. **重试边界**（补充 §7.4）：模型请求视为幂等，允许重试 429 / 5xx / 连接错误，最多 3 次，指数退避 + 抖动，总时长不超过 `deadline`；`invalid_arguments`、`permission_denied`、`approval_required`、4xx（除 429）不重试。

## 后果

- 正面：M1 只有一条网络代码路径，且核心层零供应商类型；工具 schema 与校验不可能漂移；依赖面小。
- 负面/风险：兼容层对并行工具调用的支持不一，需要在适配器内做"是否支持并行"的探测或配置开关；工具参数暂不能嵌套，遇到复杂参数需拆成多个工具或加一层"JSON 字符串参数"；`heuristic-v1` 会高估，可能过早触发压缩（M3 需在 benchmark 中记录该偏差）。
- 迁移与回滚：切换校验栈或 Provider 只需替换适配器与工具装饰层，核心层不受影响；若流式上线，`stream()` 从 `NotImplementedError` 变为实现属于向后兼容。

## 验证计划

- `tests/contract/test_openai_compat.py`：以录制 fixture 验证请求/响应双向映射，含并行工具调用、`arguments` 非法 JSON、`finish_reason=length` 三种边界。
- `tests/unit/test_tool_schema.py`：断言每个工具的 `model_json_schema()` 中 `additionalProperties is False` 且不含 `$ref`/`$defs`。
- `tests/unit/test_token_estimator.py`：ASCII 与 CJK 混合样本的估算单调性；manifest 必含估算器标识。
- 真实模型验收（手动，不进入 CI）：在示例仓库上跑通一次 `read_file` + `search_text` 的真实工具调用。
