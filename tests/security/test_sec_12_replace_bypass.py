"""SEC-12 (a): `audit_events` is append-only through the application's database layer.

This covers connections opened by `store/db.py`. It does not stop another program with
write access to the database file; detecting that is the hash chain verification of WP-08.
"""

import sqlite3

import pytest

from contextproof_agent.domain.errors import ConfigError
from contextproof_agent.store import db as db_module
from contextproof_agent.store.db import Database
from tests.helpers.store import append_linked, assert_chain

COLUMNS = ("seq", "run_id", "ts", "actor", "type", "payload_json", "prev_hash", "hash")
FORGED = "'run_x', 't2', 'model', 'forged', '{\"v\":\"forged\"}', 'c', 'd'"
ATTACKS = {
    "update": "UPDATE audit_events SET payload_json = 'forged' WHERE seq = 1",
    "update_or_replace_onto_row": "UPDATE OR REPLACE audit_events SET seq = 1 WHERE seq = 2",
    "delete": "DELETE FROM audit_events WHERE seq = 1",
    "insert_or_replace": f"INSERT OR REPLACE INTO audit_events VALUES (1, {FORGED})",
    "replace_into": f"REPLACE INTO audit_events VALUES (1, {FORGED})",
    "replace_by_rowid": (
        "INSERT OR REPLACE INTO audit_events"
        " (rowid, run_id, ts, actor, type, payload_json, prev_hash, hash)"
        f" VALUES (1, {FORGED})"
    ),
    "upsert_do_update": (
        f"INSERT INTO audit_events VALUES (1, {FORGED})"
        " ON CONFLICT (seq) DO UPDATE SET payload_json = excluded.payload_json"
    ),
}


def append(conn, note="real"):
    conn.execute(
        "INSERT INTO audit_events (run_id, ts, actor, type, payload_json, prev_hash, hash)"
        " VALUES ('run_a', 't1', 'system', 'x', ?, 'a', 'b')",
        (note,),
    )


def raw_rows(conn):
    """Storage class and exact bytes of every column of every row."""
    parts = ", ".join(f"typeof({name}), hex({name})" for name in COLUMNS)
    query = f"SELECT {parts} FROM audit_events ORDER BY seq"
    return [tuple(row) for row in conn.execute(query).fetchall()]


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "audit.db")
    database.migrate()
    await database.write(lambda c: [append(c, "first"), append(c, "second")])
    yield database
    database.close()


async def assert_rejected(database, statement):
    before = await database.read(raw_rows)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        await database.write(lambda c: c.execute(statement))
    assert await database.read(raw_rows) == before


@pytest.mark.parametrize("statement", ATTACKS.values(), ids=ATTACKS.keys())
async def test_sec_12_modification_rejected_and_row_unchanged(db, statement):
    await assert_rejected(db, statement)


async def test_sec_12_ordinary_appends_still_work(db):
    before = await db.read(raw_rows)
    await db.write(append)
    await db.write(
        lambda c: c.execute(f"INSERT INTO audit_events VALUES (10, {FORGED})"),
    )
    after = await db.read(raw_rows)
    assert after[: len(before)] == before
    assert len(after) == len(before) + 2


async def test_sec_12_rejected_replace_rolls_back_whole_transaction(db):
    before = await db.read(raw_rows)

    def append_then_replace(conn):
        append(conn, "must not survive")
        conn.execute(ATTACKS["insert_or_replace"])

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        await db.write(append_then_replace)
    assert await db.read(raw_rows) == before
    await db.write(append)
    assert len(await db.read(raw_rows)) == len(before) + 1


@pytest.mark.parametrize("statement", ATTACKS.values(), ids=ATTACKS.keys())
async def test_sec_12_enforced_after_reopen(db, statement):
    reopened = Database(db.path)
    reopened.migrate()
    try:
        await assert_rejected(reopened, statement)
    finally:
        reopened.close()


async def test_sec_12_chain_unchanged_after_replace_attempts(tmp_path):
    database = Database(tmp_path / "chain.db")
    database.migrate()
    await database.write(lambda c: [append_linked(c, {"n": n}) for n in (1, 2)])
    for name in ("insert_or_replace", "replace_into", "replace_by_rowid"):
        await assert_rejected(database, ATTACKS[name])
    assert_chain(await database.read(lambda c: c.execute("SELECT * FROM audit_events").fetchall()))
    database.close()


async def test_sec_12_writer_pragmas_read_back(db):
    def settings(conn):
        names = ("recursive_triggers", "foreign_keys", "journal_mode", "busy_timeout")
        return [conn.execute(f"PRAGMA {name}").fetchone()[0] for name in names]

    assert await db.write(settings) == [1, 1, "wal", 5000]


@pytest.mark.parametrize("pragma", ["recursive_triggers", "foreign_keys", "journal_mode"])
async def test_sec_12_open_refused_if_a_pragma_does_not_take_effect(tmp_path, monkeypatch, pragma):
    class IgnoresOnePragma(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql.startswith(f"PRAGMA {pragma}="):
                sql = "SELECT 1"
            return super().execute(sql, *args)

    real_connect = sqlite3.connect
    monkeypatch.setattr(
        db_module.sqlite3,
        "connect",
        lambda *a, **kw: real_connect(*a, factory=IgnoresOnePragma, **kw),
    )
    with pytest.raises(ConfigError, match=pragma):
        Database(tmp_path / "deaf.db")


async def test_sec_12_seq_is_the_only_uniqueness_constraint(db):
    """A new unique constraint is a new REPLACE path and needs its own attack case."""

    def constraints(conn):
        unique = [r["name"] for r in conn.execute("PRAGMA index_list(audit_events)") if r["unique"]]
        keys = [r["name"] for r in conn.execute("PRAGMA table_info(audit_events)") if r["pk"]]
        return unique, keys

    assert await db.read(constraints) == ([], ["seq"])
