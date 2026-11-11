"""工具风险分层与副作用分类（规范 §8.1）。

风险由"工具类型 + 实际参数 + 当前作用域"共同决定，本模块只承载工具的静态声明；
动态判定属于 Policy（M2）。
"""

from __future__ import annotations

from enum import StrEnum


class Risk(StrEnum):
    """静态风险等级。"""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class SideEffect(StrEnum):
    """工具是否产生副作用；决定崩溃后能否安全重放（规范 §10.2）。"""

    NONE = "none"
    LOCAL_WRITE = "local_write"
    EXTERNAL_WRITE = "external_write"
