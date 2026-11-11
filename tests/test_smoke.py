"""脚手架冒烟测试：证明包可导入、版本元数据一致、异步测试可用。

本文件在 T1 结束时被业务测试取代；在此之前它保证 CI 的三道门禁不是空跑。
"""

import importlib.metadata

import pytest

import reliable_agent


def test_package_importable() -> None:
    assert reliable_agent.__version__ == "0.1.0"


def test_version_matches_metadata() -> None:
    assert importlib.metadata.version("reliable-agent") == reliable_agent.__version__


@pytest.mark.asyncio
async def test_asyncio_plugin_available() -> None:
    async def answer() -> int:
        return 42

    assert await answer() == 42
