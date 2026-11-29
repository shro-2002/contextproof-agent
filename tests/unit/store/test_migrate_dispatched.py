"""ADR-025: existing databases gain `model_calls.dispatched` without any row changing."""

import sqlite3

import pytest

from contextproof_agent.store.db import Database
from contextproof_agent.store.migrate import SCHEMA_PATH
from tests.helpers.legacy_db import OLD_COLUMNS, make_legacy_db


def rows(path, columns: str) -> list[tuple]:
    conn = sqlite3.connect(path)
    try:
        return conn.execute(f"SELECT {columns} FROM model_calls ORDER BY call_id").fetchall()
    finally:
        conn.close()


def migrate(path) -> int:
    database = Database(path)
    try:
        return database.migrate()
    finally:
        database.close()


def column_names(path) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return [row[1] for row in conn.execute("PRAGMA table_info(model_calls)")]
    finally:
        conn.close()


def test_legacy_database_gains_the_column_and_keeps_its_rows(tmp_path):
    path = tmp_path / "legacy.db"
    make_legacy_db(path)
    before = rows(path, OLD_COLUMNS)

    assert migrate(path) == 1

    assert column_names(path)[-1] == "dispatched"
    assert rows(path, OLD_COLUMNS) == before
    assert {row[0] for row in rows(path, "dispatched")} == {None}


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "fresh"])
def test_migration_is_idempotent(tmp_path, legacy):
    path = tmp_path / "twice.db"
    if legacy:
        make_legacy_db(path)
    migrate(path)
    first = column_names(path)

    assert migrate(path) == 1

    assert column_names(path) == first
    assert first.count("dispatched") == 1


def test_fresh_schema_declares_the_column():
    assert "dispatched    INTEGER" in SCHEMA_PATH.read_text(encoding="utf-8")
