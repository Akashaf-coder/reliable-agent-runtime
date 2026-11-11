"""全局测试配置。

规范 §13 M1 验收要求"核心测试不访问真实网络"，这里用默认拒绝来兜底：
DNS 解析与建连都被替换成抛错。需要真实网络的测试必须显式标记 `@pytest.mark.network`，
而 CI 默认用 `-m "not network"` 排除它们。
"""

from __future__ import annotations

import socket
from typing import NoReturn

import pytest


def _deny(*args: object, **kwargs: object) -> NoReturn:
    raise RuntimeError(
        "测试禁止网络访问：核心测试必须保持可离线运行。"
        "如确实需要联网，请标记 @pytest.mark.network 并在 CI 中排除。"
    )


@pytest.fixture(autouse=True)
def _forbid_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("network") is not None:
        return
    monkeypatch.setattr(socket, "getaddrinfo", _deny)
    monkeypatch.setattr(socket, "create_connection", _deny)
