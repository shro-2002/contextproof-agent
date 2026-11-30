"""SEC-12: tampering outside every run's range is caught by `audit verify` with no run id."""

import asyncio

import pytest

from contextproof_agent.audit.log import AuditLog
from contextproof_agent.cli import main
from contextproof_agent.domain.models import ActionType
from contextproof_agent.store.actions import ActionStore
from contextproof_agent.store.db import Database
from contextproof_agent.store.jobs import JobStore
from tests.helpers.builders import make_trigger

EXIT_UNCHECKED = 1
EXIT_TAMPERED = 2
WHOLE_CHAIN = ["audit", "verify"]
# seq 1 to 8. The run owns 3 and 4, so its check reaches only 2 to 5.
BEFORE_RUN = ("system.started", "delivery.received")
AFTER_RUN = ("delivery.received", "control.kill_engaged", "control.kill_released", "system.stopped")


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "whole.db"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CPA_DB_PATH", str(path))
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


async def seed(db):
    """Global events around one run whose comment is anchored at the run's last event."""
    audit = AuditLog(db)
    job_id, _ = await JobStore(db).create_or_get(make_trigger())
    for kind in BEFORE_RUN:
        await audit.append("system", kind, {})
    for kind in ("run.stage_started", "run.done"):
        await audit.append("system", kind, {}, job_id)
    await ActionStore(db).mark_attempted(
        "comment",
        job_id=job_id,
        action_type=ActionType.UPSERT_COMMENT,
        params={"body": f"footer audit: `{await audit.anchor(job_id)}`"},
    )
    for kind in AFTER_RUN:
        await audit.append("system", kind, {})
    return job_id


def tamper(path, statement):
    def attack(conn):
        for verb in ("update", "delete"):
            conn.execute(f"DROP TRIGGER audit_no_{verb}")
        conn.execute(statement)

    with_db(path, lambda db: db.write(attack))


def test_sec_12_whole_chain_intact_exit_0(db_path, capsys):
    with_db(db_path, seed)

    assert main(WHOLE_CHAIN) == 0
    assert "ok: 8 events, 1 anchors checked" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("statement", "first_bad"),
    [
        ("DELETE FROM audit_events WHERE seq = 1", 2),
        ("UPDATE audit_events SET actor = 'breaker' WHERE type = 'control.kill_released'", 7),
        ("DELETE FROM audit_events WHERE type = 'control.kill_engaged'", 7),
        ("UPDATE audit_events SET payload_json = '{\"x\":1}' WHERE seq = 8", 8),
    ],
    ids=["first-event-deleted", "release-edited", "engage-deleted", "last-event-edited"],
)
def test_sec_12_tampering_outside_run_ranges_exit_2(db_path, capsys, statement, first_bad):
    job_id = with_db(db_path, seed)
    tamper(db_path, statement)

    assert main([*WHOLE_CHAIN, job_id]) == 0, "outside the run's range"
    assert main(WHOLE_CHAIN) == EXIT_TAMPERED
    assert f"first broken seq {first_bad}" in capsys.readouterr().err


def test_sec_12_whole_chain_checks_posted_anchors(db_path, capsys):
    with_db(db_path, seed)
    tamper(db_path, "DELETE FROM audit_events WHERE seq >= 4")

    assert main(WHOLE_CHAIN) == EXIT_TAMPERED
    assert "anchor" in capsys.readouterr().err


def test_sec_12_every_event_deleted_with_a_posted_anchor_exit_2(db_path, capsys):
    with_db(db_path, seed)
    tamper(db_path, "DELETE FROM audit_events")

    assert main(WHOLE_CHAIN) == EXIT_TAMPERED
    assert "anchor" in capsys.readouterr().err


def test_sec_12_empty_log_is_never_ok(db_path, capsys):
    with_db(db_path, lambda db: db.write(lambda conn: None))

    assert main(WHOLE_CHAIN) == EXIT_UNCHECKED
    assert "no audit events in the database" in capsys.readouterr().err


def test_sec_12_whole_chain_missing_database_is_not_created(db_path, capsys):
    assert main(WHOLE_CHAIN) == EXIT_UNCHECKED
    assert not db_path.exists()
    assert "no database" in capsys.readouterr().err
