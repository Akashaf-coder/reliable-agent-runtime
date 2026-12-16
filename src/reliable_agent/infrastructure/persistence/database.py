"""SQLite 连接与迁移执行器（M4-T2，ADR-0008 §1–§2）。

- 标准库 `sqlite3`，每次操作一条短连接；`isolation_level=None`（显式事务）。
- 每个连接都设置 `foreign_keys=ON` 与 `busy_timeout=5000`；初始化时启用 WAL。
- `initialize()` 幂等：读取 `schema_migrations`，执行尚未应用的向前迁移；
  若数据库版本高于代码支持版本 → `SchemaVersionError`（拒绝加载，不猜测）。
- 迁移在一个 `BEGIN IMMEDIATE` 事务里完成：失败时 DDL 与版本记录一起回滚。
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Sequence
from pathlib import Path

from reliable_agent.domain.errors import PersistenceError, SchemaVersionError
from reliable_agent.domain.ids import to_iso, utc_now
from reliable_agent.infrastructure.persistence.schema import (
    MIGRATIONS,
    Migration,
)

BUSY_TIMEOUT_MS = 5000

_SCHEMA_MIGRATIONS_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
)
"""


class SqliteDatabase:
    """一个 SQLite 文件的无状态门面：每次调用打开/关闭自己的连接。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    # ---- 连接 -------------------------------------------------------------

    def connect(self) -> sqlite3.Connection:
        """打开连接并设置每个连接都必须有的 PRAGMA。调用方负责 close。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(
            self.path,
            timeout=BUSY_TIMEOUT_MS / 1000,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        return connection

    # ---- 初始化 / 迁移 -----------------------------------------------------

    async def initialize(self) -> int:
        """启用 WAL 并应用待执行迁移，返回当前 schema 版本。"""
        return await asyncio.to_thread(self._initialize_sync)

    def _initialize_sync(self) -> int:
        connection = self.connect()
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            apply_migrations(connection, MIGRATIONS)
            return self._schema_version(connection)
        finally:
            connection.close()

    async def schema_version(self) -> int:
        """当前已应用的 schema 版本；数据库尚未初始化时返回 0。"""
        return await asyncio.to_thread(self._schema_version_sync)

    def _schema_version_sync(self) -> int:
        connection = self.connect()
        try:
            return self._schema_version(connection)
        finally:
            connection.close()

    @staticmethod
    def _schema_version(connection: sqlite3.Connection) -> int:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
        ).fetchone()
        if exists is None:
            return 0
        row = connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        return int(row[0]) if row is not None and row[0] is not None else 0

    # ---- 测试/诊断用 ------------------------------------------------------

    @staticmethod
    def table_names(connection: sqlite3.Connection) -> tuple[str, ...]:
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        ).fetchall()
        return tuple(str(row[0]) for row in rows)


def apply_migrations(
    connection: sqlite3.Connection,
    migrations: Sequence[Migration] = MIGRATIONS,
) -> int:
    """把尚未应用的迁移在同一事务内应用，返回应用后的版本。

    调用方不能已在事务中。迁移失败时整个事务回滚（包括版本记录）。
    """
    if connection.in_transaction:
        raise PersistenceError("apply_migrations 不能在已打开的事务中调用")
    expected_versions = [migration.version for migration in migrations]
    if expected_versions != list(range(1, len(migrations) + 1)):
        raise PersistenceError("迁移版本必须从 1 开始连续")

    connection.execute(_SCHEMA_MIGRATIONS_DDL)
    connection.execute("BEGIN IMMEDIATE")
    try:
        rows = connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
        applied = [int(row[0]) for row in rows]
        supported = migrations[-1].version if migrations else 0

        # 比代码新的版本或未知版本：拒绝加载，不做任何写入。
        if any(version > supported for version in applied) or any(
            version not in expected_versions for version in applied
        ):
            raise SchemaVersionError(max(applied), supported)
        if applied != list(range(1, len(applied) + 1)):
            raise PersistenceError(f"schema_migrations 不连续: {applied}")

        known = set(applied)
        for migration in migrations:
            if migration.version in known:
                continue
            for statement in migration.statements:
                connection.execute(statement)
            connection.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (migration.version, to_iso(utc_now())),
            )
        connection.execute("COMMIT")
        return supported
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise
