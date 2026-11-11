"""守卫自身的测试：证明"禁止网络"确实生效，而不是一句注释。"""

from __future__ import annotations

import socket

import pytest


def test_network_is_blocked_by_default() -> None:
    with pytest.raises(RuntimeError, match="禁止网络访问"):
        socket.create_connection(("example.com", 80))


def test_dns_resolution_is_blocked_by_default() -> None:
    with pytest.raises(RuntimeError, match="禁止网络访问"):
        socket.getaddrinfo("example.com", 443)


@pytest.mark.network
def test_marker_opts_out_of_the_guard() -> None:
    """标记为 network 时守卫不安装；这里只断言 socket 仍是可调用的原函数。"""
    assert socket.create_connection.__name__ == "create_connection"
