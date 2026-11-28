"""AuditLog: chain, redaction, transactions, anchor and subscribers."""

import asyncio
import sqlite3

import pytest

from contextproof_agent.audit.log import GENESIS_HASH, AuditLog, verify_chain
from contextproof_agent.domain.errors import AuditWriteError
from contextproof_agent.store.db import Database
from tests.helpers.clock import FrozenClock
from tests.helpers.store import assert_chain

RUN = "run_audit"
SLOW_APPENDS = 2000
QUEUE_BOUND = 1000
DEADLINE_S = 10


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "audit.db", now=FrozenClock())
    database.migrate()
    yield database
    database.close()


@pytest.fixture
def audit(db):
    return AuditLog(db)


async def rows(db):
    return await db.read(lambda c: c.execute("SELECT * FROM audit_events ORDER BY seq").fetchall())


async def run_events(audit, count, run_id=RUN):
    return [await audit.append("system", "test.event", {"n": n}, run_id) for n in range(count)]


async def execute(db, sql, *params):
    await db.write(lambda c: c.execute(sql, params))


async def test_first_event_prev_hash_zeros(audit):
    event = await audit.append("system", "system.started", {})

    assert (event.seq, event.prev_hash, GENESIS_HASH) == (1, "0" * 64, "0" * 64)
    assert len(event.hash) == 64 and event.hash != GENESIS_HASH


async def test_written_rows_follow_the_documented_chain_formula(db, audit):
    """Checked with the independent implementation in tests/helpers."""
    await audit.append("system", "a", {"z": 1, "a": ["é", None, 1.5]}, RUN)
    await audit.append("model", "b", {"nested": {"k": True}})

    assert_chain(await rows(db))


async def test_events_are_the_persisted_rows(db, audit):
    appended = await run_events(audit, 3)

    assert audit.events == appended
    assert AuditLog(db).events == appended


async def test_chain_continues_across_instances(db, audit):
    first = await audit.append("system", "a", {})
    second = await AuditLog(db).append("system", "b", {})

    assert (second.seq, second.prev_hash) == (2, first.hash)


async def test_returned_event_matches_what_was_stored(audit):
    event = await audit.append("system", "a", {"pair": (1, 2), 3: "int key"}, RUN)

    assert event.payload == {"pair": [1, 2], "3": "int key"}
    assert audit.events == [event]
    assert (await audit.verify_chain(RUN)).ok


async def test_unusual_text_is_stored_and_verifies(audit):
    payload = {"separators": "a b c\x85d", "surrogate": "x\ud800y", "nul": "a\x00b"}

    event = await audit.append("model", "a", payload, RUN)

    assert event.payload["separators"] == payload["separators"]
    assert event.payload["surrogate"] == "x\\ud800y"
    assert (await audit.verify_chain(RUN)).ok


async def test_secret_redacted_in_nested_values_and_keys(db):
    secret = "loaded-" + "value-canary"
    audit = AuditLog(db, (secret,))

    await audit.append("model", "a", {secret: [{"text": f"x {secret} y"}], "[REDACTED:secret]": 1})

    (row,) = await rows(db)
    assert secret not in row["payload_json"]
    assert row["payload_json"].count("[REDACTED:secret]") == 3
    assert len(audit.events[0].payload) == 2, "colliding keys must not drop a value"


@pytest.mark.parametrize(
    "payload",
    [{"x": object()}, {"x": float("nan")}, {"x": b"bytes"}],
    ids=["object", "nan", "bytes"],
)
async def test_unserialisable_payload_fails_closed(db, audit, payload):
    with pytest.raises(AuditWriteError):
        await audit.append("system", "a", payload)

    assert await rows(db) == []


async def test_unknown_actor_fails_closed(db, audit):
    with pytest.raises(AuditWriteError):
        await audit.append("intruder", "a", {})

    assert await rows(db) == []


async def test_database_failure_raises_audit_write_error(db, audit):
    await execute(db, "DROP TABLE audit_events")

    with pytest.raises(AuditWriteError):
        await audit.append("system", "a", {})


async def test_failed_commit_raises_audit_write_error(db, audit, monkeypatch):
    async def busy(operation):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "write", busy)

    with pytest.raises(AuditWriteError):
        await audit.append("system", "a", {})


async def test_append_in_inside_caller_transaction(db, audit):
    def commit(conn):
        conn.execute("UPDATE control_state SET reason = 'with audit'")
        first = audit.append_in(conn, "system", "a", {})
        return first, audit.append_in(conn, "system", "b", {})

    first, second = await db.write(commit)

    assert second.prev_hash == first.hash

    def roll_back(conn):
        audit.append_in(conn, "system", "lost", {})
        raise RuntimeError("caller failed")

    with pytest.raises(RuntimeError):
        await db.write(roll_back)
    assert [e.type for e in audit.events] == ["a", "b"]
    assert (await audit.append("system", "c", {})).seq == 3


async def test_append_in_outside_a_transaction_is_refused(db, audit):
    def after_rollback(conn):
        conn.execute("ROLLBACK")
        audit.append_in(conn, "system", "orphan", {})

    with pytest.raises(AuditWriteError):
        await db.write(after_rollback)

    assert audit.events == []


async def test_anchor_12_hex(audit):
    await run_events(audit, 2)
    latest = await audit.append("system", "last", {}, RUN)
    await audit.append("system", "global", {})

    anchor = await audit.anchor(RUN)

    assert anchor == latest.hash[:12]
    assert len(anchor) == 12 and int(anchor, 16) >= 0


async def test_anchor_without_events_fails_closed(audit):
    with pytest.raises(AuditWriteError):
        await audit.anchor("run_unknown")


async def test_subscriber_receives_events_after_commit(db, audit):
    queue = audit.subscribe()

    def roll_back(conn):
        audit.append_in(conn, "system", "phantom", {})
        raise RuntimeError("caller failed")

    with pytest.raises(RuntimeError):
        await db.write(roll_back)
    first = await audit.append("system", "a", {})
    second = await db.write(lambda c: audit.append_in(c, "system", "b", {}))

    received = [await asyncio.wait_for(queue.get(), DEADLINE_S) for _ in range(2)]
    assert received == [first, second]
    assert queue.empty()


async def test_identical_retry_after_rollback_is_delivered_once(db, audit):
    queue = audit.subscribe()

    def roll_back(conn):
        audit.append_in(conn, "system", "same", {})
        raise RuntimeError("caller failed")

    # Both transactions queue before either is checked, so both announce the same event.
    failed, retried = await asyncio.gather(
        db.write(roll_back), audit.append("system", "same", {}), return_exceptions=True
    )
    assert isinstance(failed, RuntimeError)
    marker = await audit.append("system", "marker", {})

    received = [await asyncio.wait_for(queue.get(), DEADLINE_S) for _ in range(2)]
    assert received == [retried, marker]


async def test_slow_subscriber_dropped_not_blocking(audit):
    slow, reader = audit.subscribe(), audit.subscribe()
    seen = []

    async def read():
        while len(seen) < SLOW_APPENDS:
            seen.append((await reader.get()).seq)

    reading = asyncio.create_task(read())
    await asyncio.wait_for(run_events(audit, SLOW_APPENDS), DEADLINE_S)
    await asyncio.wait_for(reading, DEADLINE_S)

    assert seen == list(range(1, SLOW_APPENDS + 1))
    assert slow.qsize() == QUEUE_BOUND
    while not slow.empty():
        slow.get_nowait()
    await audit.append("system", "after", {})
    await asyncio.wait_for(reader.get(), DEADLINE_S)
    assert slow.empty(), "a dropped subscriber gets nothing more"


def test_subscriber_from_a_closed_loop_never_breaks_a_write(audit):
    async def subscribe():
        audit.subscribe()

    asyncio.run(subscribe())

    assert asyncio.run(audit.append("system", "a", {})).seq == 1


async def test_verify_run_and_whole_chain(db, audit):
    await audit.append("system", "before", {})
    await run_events(audit, 3)
    await audit.append("system", "after", {})

    assert (await audit.verify_chain(RUN)).events == 3
    assert (await audit.verify_chain()).events == 5
    assert (await audit.verify_chain()).ok
    assert verify_chain(db, RUN) == await audit.verify_chain(RUN)


async def test_verify_unknown_run_is_not_ok(audit):
    await run_events(audit, 1)

    report = await audit.verify_chain("run_unknown")

    assert (report.ok, report.events, report.anchors_ok) == (False, 0, True)
