"""把契约测试的"期望响应序列"翻译成 OpenAI-compatible HTTP 响应。

T7 的适配器通过 `httpx.MockTransport` 接收这些响应，因此契约测试仍然完全离线。
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any

import httpx

from reliable_agent.domain.messages import ModelResponse
from reliable_agent.domain.protocols import ModelProvider
from reliable_agent.infrastructure.providers.openai_compat import OpenAICompatibleProvider

_BASE_URL = "https://api.test/v1"


def to_payload(response: ModelResponse) -> Mapping[str, Any]:
    message: dict[str, Any] = {
        "role": "assistant",
        "content": response.text,
    }
    if response.tool_calls:
        message["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": json.dumps(dict(call.arguments), ensure_ascii=False),
                },
            }
            for call in response.tool_calls
        ]

    payload: dict[str, Any] = {
        "id": "chatcmpl-contract",
        "object": "chat.completion",
        "model": "test-model",
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": response.finish_reason,
            }
        ],
    }
    if response.usage is not None:
        payload["usage"] = {
            "prompt_tokens": response.usage.input_tokens,
            "completion_tokens": response.usage.output_tokens,
        }
    return payload


def openai_harness(script: Sequence[ModelResponse]) -> ModelProvider:
    """契约 harness：脚本化的响应按顺序变成 200 响应。"""
    pending = deque(to_payload(item) for item in script)

    def handler(request: httpx.Request) -> httpx.Response:
        if not pending:
            return httpx.Response(500, json={"error": {"message": "contract script exhausted"}})
        return httpx.Response(200, json=pending.popleft())

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url=_BASE_URL,
    )
    return OpenAICompatibleProvider(client=client, api_key="test-key", rand=lambda: 0.0)
