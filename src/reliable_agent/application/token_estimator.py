"""token 估算器实现（ADR-0003 §5、ADR-0007 §1）。

`heuristic-v1` 的口径：

```text
文本估算 = ceil(ascii 字符数 / 4 + 非 ascii 字符数 / 1.5)
消息估算 = Σ 文本估算 + 4 * 消息条数
```

非 ASCII 字符（含中文、emoji 等）按 1.5 字符/token 计——这是保守高估，宁可多留预算。
对没有可靠 tokenizer 的供应商，估算值只用于预算判断，并必须在 manifest 里标记为估算。
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from reliable_agent.domain.context_engine import PER_MESSAGE_OVERHEAD, TokenEstimator
from reliable_agent.domain.messages import Message


class HeuristicTokenEstimator:
    """`heuristic-v1`：纯本地、零依赖、跨模型统一口径。"""

    version = "heuristic-v1"
    is_estimate = True

    def __init__(self, ascii_divisor: float = 4.0, other_divisor: float = 1.5) -> None:
        if ascii_divisor <= 0 or other_divisor <= 0:
            raise ValueError("分隔系数必须大于 0")
        self._ascii_divisor = ascii_divisor
        self._other_divisor = other_divisor

    def estimate(self, text: str) -> int:
        ascii_chars = 0
        other_chars = 0
        for char in text:
            if ord(char) < 128:
                ascii_chars += 1
            else:
                other_chars += 1
        raw = ascii_chars / self._ascii_divisor + other_chars / self._other_divisor
        return math.ceil(raw)

    def estimate_messages(self, messages: Sequence[Message]) -> int:
        """消息序列的总估算：每条消息额外加固定开销。"""
        return sum(self.estimate(message.content) for message in messages) + (
            PER_MESSAGE_OVERHEAD * len(messages)
        )


def estimator_manifest(estimator: TokenEstimator) -> dict[str, object]:
    """manifest 里的估算器字段：版本 + 是否估算（ADR-0007 §1）。"""
    return {"estimator": estimator.version, "is_estimate": estimator.is_estimate}
