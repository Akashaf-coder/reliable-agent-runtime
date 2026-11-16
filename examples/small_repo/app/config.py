"""配置加载入口。

优先级（后者覆盖前者）：
1. 代码内默认值 DEFAULT_CONFIG
2. 同目录 config.toml
3. 环境变量（以 APP_ 为前缀）
"""

from __future__ import annotations

import os
import tomllib

DEFAULT_CONFIG: dict[str, object] = {"host": "127.0.0.1", "port": 8000, "debug": False}


def load_config(path: str = "config.toml") -> dict[str, object]:
    """按 默认值 -> config.toml -> 环境变量 的顺序合并配置。"""
    merged = dict(DEFAULT_CONFIG)

    try:
        with open(path, "rb") as handle:
            merged.update(tomllib.load(handle))
    except FileNotFoundError:
        pass

    for key in ("host", "port", "debug"):
        raw = os.environ.get(f"APP_{key.upper()}")
        if raw is None:
            continue
        if key == "port":
            merged[key] = int(raw)
        elif key == "debug":
            merged[key] = raw.lower() in {"1", "true", "yes"}
        else:
            merged[key] = raw

    return merged
