import asyncio
import json
import random
import sqlite3
import threading

import pytest

from contextproof_agent.store.db import Database
from tests.helpers.builders import SECRET, make_snapshot, signed_headers, webhook_body
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider
from tests.helpers.store import append_linked, assert_chain

WRITERS = 200
ROWS_PER_WRITER = 2
THREAD_DEADLINE_S = 5
SEED = 20261128


def all_events(conn):
    return conn.execute("SELECT * FROM audit_events ORDER BY seq").fetchall()


def event_count(conn):
    return conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]


class HeldWrite:
    """A two-row transaction that stops between its rows until released."""

    def __init__(self, fail: bool = False) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.fail = fail

    def __call__(self, conn):
        append_linked(conn, {"part": 1})
        self.started.set()
        assert self.release.wait(THREAD_DEADLINE_S), "never released"
        append_linked(conn, {"part": 2})
        if self.fail:
            raise ValueError("write failed after cancel")

    async def start(self, db):
        task = asyncio.create_task(db.write(self))
        assert await asyncio.to_thread(self.started.wait, THREAD_DEADLINE_S)
        return task


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


async def test_migrate_idempotent_wal(db):
    assert db.migrate() == db.migrate() == 1
    versions = await db.read(lambda c: c.execute("SELECT * FROM schema_version").fetchall())
    mode = await db.read(lambda c: c.execute("PRAGMA journal_mode").fetchone()[0])
    assert (len(versions), mode) == (1, "wal")


async def test_writer_connection_pragmas(db):
    def pragmas(conn):
        names = ("foreign_keys", "busy_timeout")
        return [conn.execute(f"PRAGMA {name}").fetchone()[0] for name in names]

    assert await db.write(pragmas) == [1, 5000]


async def test_writes_run_on_one_dedicated_thread(db):
    names = await asyncio.gather(
        *(db.write(lambda c: threading.current_thread().name) for _ in range(20))
    )
    assert len(set(names)) == 1
    assert names[0].startswith("db-write")


async def test_failed_closure_rolls_back(db):
    def fail(conn):
        append_linked(conn, {})
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await db.write(fail)
    assert await db.read(event_count) == 0
    assert await db.write(lambda c: append_linked(c, {})) == 1


def violate_at_commit(conn):
    conn.execute("PRAGMA defer_foreign_keys=ON")
    append_linked(conn, {})
    conn.execute(
        "INSERT INTO stage_results VALUES ('missing', 'EVIDENCE', 'completed', '{}', 'a', 'b', 0)"
    )


async def test_commit_failure_rolls_back(db):
    with pytest.raises(sqlite3.IntegrityError):
        await db.write(violate_at_commit)

    assert await db.write(lambda c: append_linked(c, {})) == 1
    assert await db.read(event_count) == 1


async def test_original_error_survives_automatic_rollback(db):
    def already_rolled_back(conn):
        conn.execute("ROLLBACK")
        raise ValueError("the real cause")

    with pytest.raises(ValueError, match="the real cause"):
        await db.write(already_rolled_back)
    assert await db.write(lambda c: append_linked(c, {})) == 1


async def test_cancelled_writer_waits_for_commit(db):
    held = HeldWrite()
    task = await held.start(db)
    task.cancel()
    await settle()
    assert not task.done(), "caller gave up while the transaction was open"
    held.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await db.read(event_count) == ROWS_PER_WRITER


async def test_double_cancel_still_commits_atomically(db):
    held = HeldWrite()
    task = await held.start(db)
    for _ in range(2):
        task.cancel()
        await settle()
    follower = asyncio.create_task(db.write(event_count))
    await settle()
    assert not follower.done(), "next write ran inside the open transaction"
    held.release.set()

    assert await follower == ROWS_PER_WRITER
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_cancelled_failing_write_rolls_back_and_logs(db, caplog):
    held = HeldWrite(fail=True)
    task = await held.start(db)
    task.cancel()
    await settle()
    held.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert await db.read(event_count) == 0
    assert "write failed after cancel" in caplog.text


async def test_wait_for_timeout_leaves_no_partial_transaction(db):
    held = HeldWrite()
    releaser = threading.Timer(0.2, held.release.set)
    releaser.start()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(db.write(held), 0.05)
    assert await db.read(event_count) == ROWS_PER_WRITER
    releaser.join()


async def test_reads_are_concurrent_and_never_see_uncommitted_rows(db):
    held = HeldWrite()
    task = await held.start(db)
    assert await asyncio.wait_for(db.read(event_count), THREAD_DEADLINE_S) == 0
    held.release.set()
    await task
    assert await db.read(event_count) == ROWS_PER_WRITER


async def test_read_connection_is_read_only(db):
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        await db.read(lambda c: append_linked(c, {}))


@pytest.mark.parametrize(
    "statement", ["UPDATE audit_events SET actor = 'model'", "DELETE FROM audit_events"]
)
async def test_audit_events_append_only(db, statement):
    await db.write(lambda c: append_linked(c, {}))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        await db.write(lambda c: c.execute(statement))


class CancelStorm:
    """200 writers; victims are cancelled before submission, while queued, or mid-transaction."""

    def __init__(self, db):
        self.db = db
        self.loop = asyncio.get_running_loop()
        order = random.Random(SEED).sample(range(WRITERS), WRITERS)
        self.unstarted, self.queued, self.mid = (
            set(order[:30]),
            set(order[30:60]),
            set(order[60:100]),
        )
        self.tasks = {}

    def cancel_from_loop(self, writer, acknowledged):
        self.tasks[writer].cancel()
        acknowledged.set()

    def write_two(self, writer, conn):
        append_linked(conn, {"writer": writer, "part": 1})
        if writer in self.mid:
            acknowledged = threading.Event()
            self.loop.call_soon_threadsafe(self.cancel_from_loop, writer, acknowledged)
            assert acknowledged.wait(THREAD_DEADLINE_S)
        append_linked(conn, {"writer": writer, "part": 2})

    async def run(self):
        for writer in range(WRITERS):
            operation = self.db.write(lambda c, w=writer: self.write_two(w, c))
            self.tasks[writer] = asyncio.create_task(operation)
        for writer in self.unstarted:
            self.tasks[writer].cancel()
        await asyncio.sleep(0)  # every other writer is now submitted to the write thread
        for writer in self.queued:
            self.tasks[writer].cancel()
        return await asyncio.gather(*self.tasks.values(), return_exceptions=True)


async def test_cancel_200_writers_chain_verifies(db):
    storm = CancelStorm(db)
    results = await storm.run()
    rows = await db.read(all_events)

    cancelled = {i for i, r in enumerate(results) if isinstance(r, asyncio.CancelledError)}
    assert cancelled == storm.unstarted | storm.queued | storm.mid
    assert all(r is None for i, r in enumerate(results) if i not in cancelled)
    assert_chain(rows)
    written = [json.loads(row["payload_json"]) for row in rows]
    parts = {}
    for payload in written:
        parts.setdefault(payload["writer"], []).append(payload["part"])
    assert all(found == [1, 2] for found in parts.values()), "partial transaction"
    # Never submitted: no rows. Submitted: the transaction completes despite the cancel.
    assert set(parts) == set(range(WRITERS)) - storm.unstarted


async def test_state_survives_reopen(tmp_path, clock):
    first = Database(tmp_path / "again.db", now=clock)
    first.migrate()
    await first.write(lambda c: append_linked(c, {}))
    first.close()
    second = Database(tmp_path / "again.db", now=clock)
    assert second.migrate() == 1
    assert_chain(await second.read(all_events))
    second.close()


async def test_skeleton_on_sqlite(tmp_path):
    from contextproof_agent.config import load_settings
    from contextproof_agent.runtime.wiring import build_runtime
    from tests.integration.test_skeleton_e2e import post_webhook, run_until_terminal

    path = tmp_path / "skeleton.db"
    settings = load_settings({"GITHUB_WEBHOOK_SECRET": SECRET, "CPA_DB_PATH": str(path)})
    runtime = build_runtime(settings, forge=FakeForge(make_snapshot()), provider=ScriptedProvider())
    body = webhook_body()
    response = await post_webhook(runtime, body, signed_headers(body))
    job_id = response.json()["data"]["job_id"]
    await run_until_terminal(runtime, job_id)
    runtime.close()

    with sqlite3.connect(path) as conn:
        job = conn.execute("SELECT state, started_at FROM jobs").fetchone()
        stages = conn.execute("SELECT stage, status FROM stage_results ORDER BY rowid").fetchall()
    assert job[0] == "DONE" and job[1] is not None
    assert [stage for stage, _ in stages] == [
        "SNAPSHOTTING", "EXTRACTING", "EVIDENCE", "CLASSIFYING",
        "VERIFYING", "PLANNING", "ACTING", "REPORTING",
    ]  # fmt: skip
    assert {status for _, status in stages} == {"completed"}
