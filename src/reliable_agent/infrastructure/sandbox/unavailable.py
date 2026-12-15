"""`UnavailableSandbox`：显式表示"当前没有可用的隔离层"。

它不会伪装成已隔离——`probe()` 恒为 False。配置要求沙箱时，装配阶段会直接失败
（`AgentService` 检查），而不是让工具在"看起来被隔离"的假象下执行。
"""

from __future__ import annotations


class UnavailableSandbox:
    """没有沙箱能力的占位实现。"""

    name = "unavailable"

    def __init__(self, reason: str = "M2 未提供容器沙箱实现") -> None:
        self._reason = reason

    @property
    def reason(self) -> str:
        return self._reason

    def probe(self) -> bool:
        return False
