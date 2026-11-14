"""真实模型冒烟测试：验证 OpenAI-compatible 适配器能打通真实端点。

默认不进入 CI（需要真实密钥）。用法：

```bash
export RAR_PROVIDER_BASE_URL=https://api.deepseek.com/v1
export RAR_PROVIDER_API_KEY=sk-...
export RAR_PROVIDER_MODEL=deepseek-chat
uv run python scripts/smoke_provider.py
```

脚本只发一次请求，打印文本、工具调用与用量；不会打印密钥。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.domain.messages import Message, ModelRequest
from reliable_agent.infrastructure.providers.openai_compat import OpenAICompatibleProvider


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        print(f"缺少环境变量 {name}", file=sys.stderr)
        raise SystemExit(2)
    return value


def _tool_schema() -> dict[str, object]:
    return {
        "name": "read_file",
        "description": "读取工作区内的 UTF-8 文本文件",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        },
        "risk": "low",
        "side_effect": "none",
    }


async def main() -> int:
    base_url = os.environ.get("RAR_PROVIDER_BASE_URL", "https://api.openai.com/v1")
    api_key = _require("RAR_PROVIDER_API_KEY")
    model = _require("RAR_PROVIDER_MODEL")

    provider = OpenAICompatibleProvider(base_url=base_url, api_key=api_key, timeout_seconds=60)
    request = ModelRequest(
        messages=[
            Message(
                id="msg_smoke",
                role="user",
                content="用一句话说明你会先用哪个工具了解一个陌生仓库，不要真的调用。",
                created_at=to_iso(utc_now()),
            )
        ],
        tools=[_tool_schema()],
        model=model,
        temperature=0.0,
        max_output_tokens=128,
        request_id="req_smoke",
    )

    try:
        response = await provider.complete(request)
    finally:
        await provider.aclose()

    print(f"model: {model}")
    print(f"endpoint: {base_url}")
    print(f"finish_reason: {response.finish_reason}")
    print(f"text: {response.text}")
    print(f"tool_calls: {json.dumps([c.name for c in response.tool_calls], ensure_ascii=False)}")
    if response.usage is not None:
        print(f"usage: input={response.usage.input_tokens} output={response.usage.output_tokens}")
    print(f"workspace: {Path.cwd()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
