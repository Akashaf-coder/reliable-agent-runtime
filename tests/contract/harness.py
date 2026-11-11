"""Provider 契约测试的共享骨架。

契约只使用 `ModelProvider` 的公开语义：给定一段剧本响应，`complete()` 必须返回等价的
供应商无关响应。具体实现如何把它变成 HTTP 请求（或根本不经网络）不进入契约。

新增实现（T7 的 OpenAI 兼容适配器）只需提供一个新的 harness，加到
`test_model_provider.py` 的参数列表里。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from reliable_agent.domain.ids import new_id, to_iso, utc_now
from reliable_agent.domain.messages import Message, ModelRequest, ModelResponse
from reliable_agent.domain.protocols import ModelProvider
from reliable_agent.infrastructure.providers.fake import FakeProvider, Step


class ProviderHarness(Protocol):
    """把"期望的响应序列"变成一个可调用的 Provider。"""

    def __call__(self, script: Sequence[ModelResponse]) -> ModelProvider: ...


def fake_harness(script: Sequence[ModelResponse]) -> ModelProvider:
    """假 Provider：直接按剧本返回。"""
    return FakeProvider([Step(response=response) for response in script])


def make_request(
    model: str = "test-model",
    *,
    request_id: str = "req_1",
    messages: Sequence[Message] | None = None,
) -> ModelRequest:
    """构造一个最小但合法的请求（默认单条 user 消息）。"""
    return ModelRequest(
        messages=list(messages)
        if messages is not None
        else [
            Message(
                id=new_id("msg"),
                role="user",
                content="列出配置文件里的键名",
                created_at=to_iso(utc_now()),
            )
        ],
        tools=[],
        model=model,
        request_id=request_id,
    )
