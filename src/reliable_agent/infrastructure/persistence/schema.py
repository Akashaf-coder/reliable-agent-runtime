"""SQLite schema 与迁移定义（M4-T2，ADR-0008 §2）。

schema v1 与 ADR-0008 §2 的 DDL 一一对应；迁移只向前。每次修改 schema 要新增
`Migration(version=n, ...)` 并让 `SCHEMA_VERSION` 自动前进，绝不能改已发布的迁移。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Migration:
    """一次向前迁移：一个版本号 + 一组按顺序执行的 SQL 语句。"""

    version: int
    name: str
    statements: tuple[str, ...]


SCHEMA_V1: tuple[str, ...] = (
    """
    CREATE TABLE conversation (
        conversation_id TEXT PRIMARY KEY,
        current_run_id  TEXT NOT NULL,
        created_at      TEXT NOT NULL,
        updated_at      TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE run_state (
        run_id           TEXT PRIMARY KEY,
        conversation_id  TEXT NOT NULL REFERENCES conversation(conversation_id) ON DELETE CASCADE,
        status           TEXT NOT NULL,
        step             INTEGER NOT NULL,
        pending_approval TEXT,
        summary          TEXT,
        facts_json       TEXT NOT NULL,
        version          INTEGER NOT NULL,
        updated_at       TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE message (
        id              TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversation(conversation_id) ON DELETE CASCADE,
        seq             INTEGER NOT NULL,
        role            TEXT NOT NULL,
        content         TEXT NOT NULL,
        created_at      TEXT NOT NULL,
        tool_call_id    TEXT,
        metadata_json   TEXT NOT NULL,
        UNIQUE (conversation_id, seq)
    )
    """,
    """
    CREATE TABLE event (
        seq              INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id         TEXT UNIQUE NOT NULL,
        conversation_id  TEXT,
        run_id           TEXT,
        event_type       TEXT NOT NULL,
        timestamp        TEXT NOT NULL,
        step_id          INTEGER,
        tool_call_id     TEXT,
        model_request_id TEXT,
        status           TEXT,
        duration_ms      INTEGER,
        error_code       TEXT,
        attributes_json  TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE tool_call (
        call_id     TEXT PRIMARY KEY,
        run_id      TEXT NOT NULL REFERENCES run_state(run_id) ON DELETE CASCADE,
        tool_name   TEXT NOT NULL,
        args_digest TEXT NOT NULL,
        state       TEXT NOT NULL,
        attempts    INTEGER NOT NULL DEFAULT 0,
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL,
        result_json TEXT
    )
    """,
    """
    CREATE TABLE approval (
        approval_id  TEXT PRIMARY KEY,
        run_id       TEXT NOT NULL REFERENCES run_state(run_id) ON DELETE CASCADE,
        tool_call_id TEXT NOT NULL,
        args_digest  TEXT NOT NULL,
        scope        TEXT NOT NULL,
        granted_at   TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE conversation_turn_lease (
        conversation_id TEXT PRIMARY KEY,
        holder          TEXT NOT NULL,
        acquired_at     REAL NOT NULL,
        expires_at      REAL NOT NULL
    )
    """,
    "CREATE INDEX idx_event_run ON event(run_id, seq)",
    "CREATE INDEX idx_tool_call_run ON tool_call(run_id)",
    "CREATE INDEX idx_approval_run ON approval(run_id)",
)

MIGRATIONS: tuple[Migration, ...] = (
    Migration(version=1, name="initial_schema", statements=SCHEMA_V1),
)

SCHEMA_VERSION: int = MIGRATIONS[-1].version

# 迁移清单必须从 1 开始连续；不一致属于编码错误，导入时就暴露。
if [migration.version for migration in MIGRATIONS] != list(range(1, SCHEMA_VERSION + 1)):
    raise RuntimeError("MIGRATIONS 的版本号必须从 1 开始连续")
if len({migration.name for migration in MIGRATIONS}) != len(MIGRATIONS):
    raise RuntimeError("MIGRATIONS 的 name 不能重复")
