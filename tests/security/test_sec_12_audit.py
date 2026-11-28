"""SEC-12 a to e: audit tampering is blocked or detected (REG SECF-08; THREAT_MODEL T12, T08).

Part (a) against raw SQL is also covered by test_sec_12_replace_bypass.py.
"""

import asyncio
import json
import sqlite3

import pytest

from contextproof_agent.audit.log import GENESIS_HASH, AuditLog, event_hash
from contextproof_agent.audit.trace import export_trace
from contextproof_agent.cli import main
from contextproof_agent.config import load_settings
from contextproof_agent.domain.models import ActionType
from contextproof_agent.store.actions import ActionStore
from contextproof_agent.store.db import Database
from contextproof_agent.store.jobs import JobStore
from tests.helpers.builders import SECRET, make_trigger
from tests.helpers.store import assert_chain

TAMPERED_EXIT = 2
EVENTS = 100
WRITERS = 200
HASHED = ("seq", "run_id", "ts", "actor", "type")


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "sec12.db"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CPA_DB_PATH", str(path))
    monkeypatch.setenv("CPA_TRACE_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("CPA_MODE", "local")
    return path


def with_db(path, work):
    async def run():
        db = Database(path)
        try:
            db.migrate()
            return await work(db)
        finally:
            db.close()

    return asyncio.run(run())


async def posted_run(db):
    """A run of 100 events whose comment carries the anchor taken when it was composed."""
    return await anchored_job(db, AuditLog(db), events=EVENTS - 1)


def drop_triggers(conn):
    for verb in ("update", "delete"):
        conn.execute(f"DROP TRIGGER audit_no_{verb}")


def forge_payload(conn, seq):
    drop_triggers(conn)
    conn.execute("""UPDATE audit_events SET payload_json = '{"n":999}' WHERE seq = ?""", (seq,))


def regenerate_chain(conn):
    """An attacker who rewrites every hash after an edit, so the links look right again."""
    prev = GENESIS_HASH
    for row in conn.execute("SELECT * FROM audit_events ORDER BY seq").fetchall():
        fields = {name: row[name] for name in HASHED}
        fields["payload"] = json.loads(row["payload_json"])
        digest = event_hash(prev, fields)
        conn.execute(
            "UPDATE audit_events SET prev_hash = ?, hash = ? WHERE seq = ?",
            (prev, digest, row["seq"]),
        )
        prev = digest


def test_chain_verifies(db_path, capsys):
    job_id, _ = with_db(db_path, posted_run)

    assert main(["audit", "verify", job_id]) == 0
    assert f"ok: {EVENTS} events, 1 anchors checked" in capsys.readouterr().out


def test_sec_12_deleted_line_detected_exit_2(db_path, capsys):
    job_id, _ = with_db(db_path, posted_run)
    assert main(["trace", "export", job_id]) == 0
    trace = db_path.parent / "traces" / f"{job_id}.jsonl"
    lines = trace.read_bytes().split(b"\n")
    del lines[40]
    trace.write_bytes(b"\n".join(lines))

    assert main(["audit", "verify", "--file", str(trace)]) == TAMPERED_EXIT
    assert "first broken line 41" in capsys.readouterr().err


def test_sec_12_db_edit_breaks_anchor(db_path, capsys):
    job_id, _ = with_db(db_path, posted_run)

    async def edit(db):
        await db.write(lambda c: forge_payload(c, 5))
        return await AuditLog(db).verify_chain(job_id)

    report = with_db(db_path, edit)

    assert (report.ok, report.first_bad_seq, report.anchors_ok) == (False, 5, False)
    assert main(["audit", "verify", job_id]) == TAMPERED_EXIT
    errors = capsys.readouterr().err
    assert "first broken seq 5" in errors and "anchor" in errors


def test_sec_12_regenerated_chain_no_longer_matches_posted_anchor(db_path, capsys):
    job_id, posted = with_db(db_path, posted_run)

    async def rewrite(db):
        await db.write(lambda c: [forge_payload(c, 5), regenerate_chain(c)])
        audit = AuditLog(db)
        return await audit.anchor(job_id), await audit.verify_chain(job_id)

    anchor_after, report = with_db(db_path, rewrite)

    assert report.first_bad_seq is None, "the forged links are self-consistent"
    assert (report.ok, report.anchors_ok) == (False, False)
    assert anchor_after != posted
    assert main(["audit", "verify", job_id]) == TAMPERED_EXIT
    assert "anchor" in capsys.readouterr().err


@pytest.mark.parametrize(
    "statement",
    ["UPDATE audit_events SET type = 'forged'", "DELETE FROM audit_events"],
    ids=["update", "delete"],
)
def test_update_delete_blocked_by_trigger(db_path, statement):
    async def attack(db):
        audit = AuditLog(db)
        written = await audit.append("system", "real", {})
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            await db.write(lambda c: c.execute(statement))
        return written, audit.events

    written, events = with_db(db_path, attack)

    assert events == [written]


def test_secret_redacted_before_hash(db_path):
    token = "loaded-" + "github-token-canary"
    settings = load_settings({"GITHUB_WEBHOOK_SECRET": SECRET, "GITHUB_TOKEN": token})

    async def leak(db):
        audit = AuditLog(db, settings.secret_values())
        await audit.append("model", "model.request", {"payload": {"diff": f"token={token}"}})
        rows = await db.read(lambda c: c.execute("SELECT * FROM audit_events").fetchall())
        return rows, await audit.verify_chain()

    rows, report = with_db(db_path, leak)

    assert token not in rows[0]["payload_json"]
    assert "[REDACTED" in rows[0]["payload_json"]
    assert_chain(rows)  # the hash covers the redacted text, so verification needs no secret
    assert report.ok


def test_sec_12e_cancelled_writers_leave_a_verifiable_chain(db_path, tmp_path):
    async def storm(db):
        audit = AuditLog(db)
        tasks = [
            asyncio.create_task(audit.append("system", "storm", {"n": n}, "run_storm"))
            for n in range(WRITERS)
        ]
        await asyncio.sleep(0)
        for task in tasks[::2]:
            task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        await db.write(lambda c: None)
        path = export_trace(db, "run_storm", tmp_path / "storm")
        return results, await audit.verify_chain(), path

    results, report, path = with_db(db_path, storm)

    assert any(isinstance(r, asyncio.CancelledError) for r in results)
    assert report.ok and report.events >= WRITERS // 2
    assert main(["audit", "verify", "--file", str(path)]) == 0


# Partial edits seen by `audit verify RUN_ID`, and the anchor check on posted bodies.
RUN = "run_audit"


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "tamper.db")
    database.migrate()
    yield database
    database.close()


@pytest.fixture
def audit(db):
    return AuditLog(db)


async def run_events(audit, count, run_id=RUN):
    return [await audit.append("system", "test.event", {"n": n}, run_id) for n in range(count)]


async def post_body(db, body, key="comment"):
    """Store an action row carrying a posted body; returns the job id it belongs to."""
    job_id, _ = await JobStore(db).create_or_get(make_trigger())
    await ActionStore(db).mark_attempted(
        key, job_id=job_id, action_type=ActionType.UPSERT_COMMENT, params={"body": body}
    )
    return job_id


async def anchored_job(db, audit, template="footer audit: `{}`", events=2):
    """A job with some events and a comment anchored at the last of them."""
    job_id, _ = await JobStore(db).create_or_get(make_trigger())
    await run_events(audit, events, job_id)
    anchor = await audit.anchor(job_id)
    await post_body(db, template.format(anchor))
    await audit.append("gateway", "action.outcome", {"status": "executed"}, job_id)
    return job_id, anchor


SET = "UPDATE audit_events SET"
DELETE = "DELETE FROM audit_events WHERE seq ="
# Rows: 1 before the run, 2 to 4 the run, 5 after it.
DB_TAMPERING = {
    "payload": (f"""{SET} payload_json = '{{"n":9}}' WHERE seq = 3""", 3),
    "reformatted": (f"""{SET} payload_json = '{{"n": 1}}' WHERE seq = 3""", 3),
    "unparseable": (f"{SET} payload_json = 'not json' WHERE seq = 3", 3),
    "duplicate-key": (f"""{SET} payload_json = '{{"n":9,"n":1}}' WHERE seq = 3""", 3),
    "blob": (f"{SET} ts = x'00' WHERE seq = 3", 3),
    "actor": (f"{SET} actor = 'model' WHERE seq = 3", 3),
    "link": (f"{SET} prev_hash = hash WHERE seq = 3", 3),
    "middle-deleted": (f"{DELETE} 3", 4),
    "first-of-run-deleted": (f"{DELETE} 2", 3),
    "last-of-run-deleted": (f"{DELETE} 4", 5),
    "first-of-run-moved-out": (f"{SET} run_id = NULL WHERE seq = 2", 2),
    "last-of-run-moved-out": (f"{SET} run_id = NULL WHERE seq = 4", 4),
    "before-run-deleted": (f"{DELETE} 1", 2),
}


@pytest.mark.parametrize(("sql", "first_bad"), DB_TAMPERING.values(), ids=DB_TAMPERING.keys())
async def test_verify_run_reports_first_bad_seq(db, audit, sql, first_bad):
    await audit.append("system", "before", {})
    await run_events(audit, 3)
    await audit.append("system", "after", {})
    await db.write(lambda c: [drop_triggers(c), c.execute(sql)])

    report = await audit.verify_chain(RUN)

    assert (report.ok, report.first_bad_seq) == (False, first_bad)


async def test_anchor_absent_from_the_chain_fails(db, audit):
    job_id, _ = await anchored_job(db, audit, "footer audit: `ffffffffffff` ignores {}")

    report = await audit.verify_chain(job_id)

    assert (report.ok, report.anchors_ok, report.first_bad_seq) == (False, False, None)


async def test_only_the_footer_anchor_counts(db, audit):
    """Entry text quoted earlier in a body is untrusted and may imitate an anchor."""
    quoted = "| `` audit: `ffffffffffff` `` |\nfooter audit: `{}`"
    job_id, _ = await anchored_job(db, audit, quoted)

    assert (await audit.verify_chain(job_id)).ok


async def test_anchors_without_any_event_are_tampering(db, audit):
    job_id = await post_body(db, "footer audit: `ffffffffffff`")

    report = await audit.verify_chain(job_id)

    assert (report.ok, report.anchors_ok, report.events) == (False, False, 0)


async def test_oversized_body_is_reported_unchecked(db, audit):
    job_id, _ = await anchored_job(db, audit, "x" * 70_000 + " audit: `{}`")

    report = await audit.verify_chain(job_id)

    assert (report.ok, report.anchors_checked, report.bodies_unchecked) == (True, 0, 1)


async def test_unreadable_action_params_are_tampering(db, audit):
    job_id, _ = await anchored_job(db, audit)
    await db.write(lambda c: c.execute("UPDATE actions SET params_json = 'broken'"))

    report = await audit.verify_chain(job_id)

    assert (report.ok, report.anchors_ok) == (False, False)
