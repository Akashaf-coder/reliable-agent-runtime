"""M4-T2：SQLite schema v1 与迁移执行器（ADR-0008 §1–§2）。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from reliable_agent.domain.errors import PersistenceError, SchemaVersionError
from reliable_agent.infrastructure.persistence import (
    BUSY_TIMEOUT_MS,
    MIGRATIONS,
    SCHEMA_VERSION,
    Migration,
    SqliteDatabase,
    apply_migrations,
)

EXPECTED_TABLES = {
    "approval",
    "conversation",
    "conversation_turn_lease",
    "event",
    "message",
    "run_state",
    "schema_migrations",
    "tool_call",
}
EXPECTED_INDEXES = {"idx_event_run", "idx_tool_call_run", "idx_approval_run"}


def _table_names(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {str(row[0]) for row in rows}


def _index_names(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'index' AND name LIKE 'idx_%'"
    ).fetchall()
    return {str(row[0]) for row in rows}


def test_migration_catalog_is_contiguous() -> None:
    assert [migration.version for migration in MIGRATIONS] == list(range(1, SCHEMA_VERSION + 1))
    assert SCHEMA_VERSION == 1
    assert len({migration.name for migration in MIGRATIONS}) == len(MIGRATIONS)
    assert all(migration.statements for migration in MIGRATIONS)


async def test_fresh_database_gets_schema_v1(tmp_path: Path) -> None:
    db = SqliteDatabase(tmp_path / "state.db")

    assert await db.schema_version() == 0
    version = await db.initialize()

    assert version == SCHEMA_VERSION == 1
    assert await db.schema_version() == 1
    connection = db.connect()
    try:
        assert _table_names(connection) == EXPECTED_TABLES
        assert _index_names(connection) == EXPECTED_INDEXES
        row = connection.execute("SELECT version FROM schema_migrations").fetchall()
        assert [int(item[0]) for item in row] == [1]
    finally:
        connection.close()


async def test_initialize_is_idempotent(tmp_path: Path) -> None:
    db = SqliteDatabase(tmp_path / "state.db")

    await db.initialize()
    await db.initialize()
    await db.initialize()

    connection = db.connect()
    try:
        rows = connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert [int(row[0]) for row in rows] == [1]
    finally:
        connection.close()


async def test_initialize_uses_wal_and_connection_pragmas(tmp_path: Path) -> None:
    db = SqliteDatabase(tmp_path / "state.db")
    await db.initialize()

    connection = db.connect()
    try:
        mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == BUSY_TIMEOUT_MS
    finally:
        connection.close()


async def test_initialize_creates_parent_directories(tmp_path: Path) -> None:
    db = SqliteDatabase(tmp_path / "nested" / "deep" / "state.db")

    assert await db.initialize() == 1
    assert db.path.is_file()


async def test_foreign_keys_cascade_from_conversation(tmp_path: Path) -> None:
    db = SqliteDatabase(tmp_path / "state.db")
    await db.initialize()
    connection = db.connect()
    try:
        connection.execute("INSERT INTO conversation VALUES ('conv_1', 'run_1', 't0', 't0')")
        connection.execute(
            "INSERT INTO run_state VALUES "
            "('run_1', 'conv_1', 'CREATED', 0, NULL, NULL, '{}', 0, 't0')"
        )
        connection.execute(
            "INSERT INTO message VALUES ('msg_1', 'conv_1', 0, 'user', 'hi', 't0', NULL, '{}')"
        )
        connection.execute("DELETE FROM conversation WHERE conversation_id = 'conv_1'")

        assert connection.execute("SELECT COUNT(*) FROM run_state").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM message").fetchone()[0] == 0
    finally:
        connection.close()


async def test_newer_schema_version_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    connection.execute("INSERT INTO schema_migrations VALUES (99, 't0')")
    connection.commit()
    connection.close()
    db = SqliteDatabase(path)

    with pytest.raises(SchemaVersionError) as excinfo:
        await db.initialize()

    assert excinfo.value.found == 99
    assert excinfo.value.supported == SCHEMA_VERSION
    assert await db.schema_version() == 99
    connection = sqlite3.connect(path)
    try:
        assert _table_names(connection) == {"schema_migrations"}
    finally:
        connection.close()


async def test_failed_migration_rolls_back_ddl_and_version_row(tmp_path: Path) -> None:
    db = SqliteDatabase(tmp_path / "state.db")
    connection = db.connect()
    try:
        broken = (
            *MIGRATIONS,
            Migration(
                version=2,
                name="broken",
                statements=(
                    "CREATE TABLE tmp_should_rollback (id INTEGER)",
                    "THIS IS NOT VALID SQL",
                ),
            ),
        )
        with pytest.raises(sqlite3.OperationalError):
            apply_migrations(connection, broken)

        assert connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 0
        assert "conversation" not in _table_names(connection)
        assert "tmp_should_rollback" not in _table_names(connection)
    finally:
        connection.close()

    # 回滚后仍能用真实迁移从干净状态完成初始化
    assert await db.initialize() == 1


async def test_apply_migrations_rejects_existing_transaction(tmp_path: Path) -> None:
    db = SqliteDatabase(tmp_path / "state.db")
    connection = db.connect()
    try:
        connection.execute("BEGIN IMMEDIATE")
        with pytest.raises(PersistenceError):
            apply_migrations(connection)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        connection.close()


def test_migration_statements_are_immutable_tuple() -> None:
    assert isinstance(MIGRATIONS, tuple)
    assert isinstance(MIGRATIONS[0].statements, tuple)
