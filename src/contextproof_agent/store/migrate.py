"""Idempotent schema setup. Runs inside one write transaction supplied by Database."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

SCHEMA_VERSION = 1
SCHEMA_PATH = Path(__file__).with_name("schema.sql")
# Columns added after version 1 shipped. Adding a nullable column rewrites no row.
ADDED_COLUMNS = (("model_calls", "dispatched", "INTEGER"),)


def _statements(script: str) -> Iterator[str]:
    """Split a script so it runs statement by statement (`executescript` would auto-commit)."""
    pending = ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""


def _current_version(conn: sqlite3.Connection) -> int | None:
    table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()
    if table is None:
        return None
    return conn.execute("SELECT version FROM schema_version").fetchone()[0]


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    """Existing rows read NULL in a new column; nothing is back-filled."""
    for table, column, kind in ADDED_COLUMNS:
        present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in present:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def apply_schema(conn: sqlite3.Connection, now: str) -> int:
    if (version := _current_version(conn)) is not None:
        _add_missing_columns(conn)
        return version
    for statement in _statements(SCHEMA_PATH.read_text(encoding="utf-8")):
        conn.execute(statement)
    conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
    conn.execute(
        "INSERT INTO control_state (id, kill_switch, generation, reason, changed_at, changed_by)"
        " VALUES (1, 'released', 0, NULL, ?, 'startup')",
        (now,),
    )
    return SCHEMA_VERSION
