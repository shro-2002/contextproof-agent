"""Trace export, file verification and the `audit` / `trace` commands."""

import asyncio
import json

import pytest

from contextproof_agent.audit.log import AuditLog, canonical_json, event_hash
from contextproof_agent.audit.trace import export_trace, verify_file
from contextproof_agent.cli import main
from contextproof_agent.domain.errors import PolicyViolation
from contextproof_agent.domain.models import AuditEvent
from contextproof_agent.store.db import Database

RUN = "run_trace"
OTHER = "run_other"
TAMPERED_EXIT = 2


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "trace.db"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CPA_DB_PATH", str(path))
    monkeypatch.setenv("CPA_TRACE_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("CPA_MODE", "local")
    return path


def seed(path, *events):
    """Append `(type, run_id)` events and return them."""

    async def write():
        db = Database(path)
        try:
            db.migrate()
            audit = AuditLog(db)
            return [
                await audit.append("system", kind, {"text": "é \x85 line"}, run_id)
                for kind, run_id in events
            ]
        finally:
            db.close()

    return asyncio.run(write())


INTERLEAVED = (
    ("system.started", None),
    ("run.stage_started", RUN),
    ("control.kill_engaged", None),
    ("run.stage_started", OTHER),
    ("run.done", RUN),
    ("system.stopped", None),
)


def export(path, run_id=RUN, out_dir=None):
    db = Database(path)
    try:
        return export_trace(db, run_id, out_dir or path.parent / "traces")
    finally:
        db.close()


@pytest.fixture
def trace(db_path):
    seed(db_path, *INTERLEAVED)
    return export(db_path)


def lines_of(path):
    return path.read_bytes().split(b"\n")[:-1]


def rewrite(path, lines):
    path.write_bytes(b"".join(line + b"\n" for line in lines))


def test_export_contiguous_includes_global_events(db_path):
    events = seed(db_path, *INTERLEAVED)

    path = export(db_path)

    assert path == db_path.parent / "traces" / f"{RUN}.jsonl"
    exported = [AuditEvent.model_validate_json(line) for line in lines_of(path)]
    assert exported == events[1:5]
    assert [e.type for e in exported][1] == "control.kill_engaged"


async def test_export_works_inside_a_running_loop(tmp_path):
    db = Database(tmp_path / "loop.db")
    db.migrate()
    try:
        await AuditLog(db).append("system", "a", {}, RUN)
        path = export_trace(db, RUN, tmp_path / "out")
    finally:
        db.close()
    assert verify_file(path).ok
    assert [p.name for p in path.parent.iterdir()] == [f"{RUN}.jsonl"]


def test_export_replaces_an_earlier_trace(db_path):
    seed(db_path, ("a", RUN))
    export(db_path)
    seed(db_path, ("b", RUN))

    assert verify_file(export(db_path)).events == 2


@pytest.mark.parametrize("run_id", ["../escape", "a/b", "", ".hidden", "x" * 65])
def test_export_rejects_unsafe_run_id(db_path, run_id):
    seed(db_path, ("a", run_id))

    with pytest.raises(PolicyViolation, match="invalid run id"):
        export(db_path, run_id)
    assert not (db_path.parent / "traces").exists()


def test_export_unknown_run_writes_nothing(db_path):
    seed(db_path, ("a", RUN))

    with pytest.raises(PolicyViolation):
        export(db_path, "run_unknown")
    assert not (db_path.parent / "traces").exists()


def test_verify_file_accepts_a_fresh_export(trace):
    report = verify_file(trace)

    assert (report.ok, report.events, report.first_bad_line) == (True, 4, None)


def test_verify_file_tolerates_crlf_line_endings(trace):
    trace.write_bytes(trace.read_bytes().replace(b"\n", b"\r\n"))

    assert verify_file(trace).ok


def edited(line, **changes):
    return canonical_json(json.loads(line) | changes).encode()


def rehashed(line, **changes):
    """An edit whose own hash is recomputed, so only the link rules can object."""
    record = json.loads(line) | changes
    fields = {key: value for key, value in record.items() if key not in ("prev_hash", "hash")}
    return edited(line, **changes, hash=event_hash(record["prev_hash"], fields))


TAMPERING = {
    "payload": (lambda ls: [ls[0], edited(ls[1], payload={}), *ls[2:]], 2),
    "extra-field": (lambda ls: [ls[0], edited(ls[1], note="x"), *ls[2:]], 2),
    "duplicate-key": (lambda ls: [ls[0], b'{"actor":"model",' + ls[1][1:], *ls[2:]], 2),
    "whitespace": (lambda ls: [ls[0], ls[1] + b" ", *ls[2:]], 2),
    "not-json": (lambda ls: [ls[0], b"{", *ls[2:]], 2),
    "not-object": (lambda ls: [b"[]", *ls[1:]], 1),
    "not-utf8": (lambda ls: [ls[0], b"\xff\xfe", *ls[2:]], 2),
    "deeply-nested": (lambda ls: [b"[" * 100_000, *ls[1:]], 1),
    "blank-line": (lambda ls: [ls[0], b"", *ls[1:]], 2),
    "inserted-copy": (lambda ls: [ls[0], ls[0], *ls[1:]], 2),
    "reordered": (lambda ls: [ls[0], ls[2], ls[1], ls[3]], 2),
    "genesis-link-mid-chain": (lambda ls: [rehashed(ls[0], prev_hash="0" * 64), *ls[1:]], 1),
    "first-event-without-genesis": (lambda ls: [rehashed(ls[0], seq=1), *ls[1:]], 1),
    "relinked": (lambda ls: [ls[0], rehashed(ls[1], prev_hash="a" * 64), *ls[2:]], 2),
}


@pytest.mark.parametrize(("tamper", "first_bad"), TAMPERING.values(), ids=TAMPERING.keys())
def test_verify_file_names_the_first_bad_line(trace, tamper, first_bad):
    rewrite(trace, tamper(lines_of(trace)))

    report = verify_file(trace)

    assert (report.ok, report.first_bad_line) == (False, first_bad)


def test_verify_file_rejects_an_empty_file(tmp_path):
    empty = tmp_path / "empty.jsonl"
    empty.write_bytes(b"")

    assert verify_file(empty).first_bad_line == 1


def test_cli_trace_export_then_verify_file(db_path, capsys):
    seed(db_path, *INTERLEAVED)

    assert main(["trace", "export", RUN]) == 0
    path = db_path.parent / "traces" / f"{RUN}.jsonl"
    assert str(path) in capsys.readouterr().out

    assert main(["audit", "verify", "--file", str(path)]) == 0
    assert "ok: 4 events" in capsys.readouterr().out


def test_cli_verify_file_needs_no_database(db_path, trace, capsys):
    db_path.unlink()

    assert main(["audit", "verify", "--file", str(trace)]) == 0
    assert not db_path.exists()


@pytest.mark.parametrize(
    "command",
    [["audit", "verify", RUN], ["trace", "export", RUN]],
    ids=["verify", "export"],
)
def test_cli_missing_database_is_not_created(db_path, capsys, command):
    assert main(command) == 1
    assert not db_path.exists()
    assert "no database" in capsys.readouterr().err


@pytest.mark.parametrize(
    "command",
    [["audit", "verify", "run_unknown"], ["trace", "export", "run_unknown"]],
    ids=["verify", "export"],
)
def test_cli_unknown_run_exits_1(db_path, capsys, command):
    seed(db_path, ("a", RUN))

    assert main(command) == 1
    assert "no audit events" in capsys.readouterr().err


def test_cli_unreadable_inputs_exit_1(db_path, capsys):
    assert main(["audit", "verify", "--file", "missing.jsonl"]) == 1
    db_path.write_bytes(b"not a database" * 100)
    assert main(["audit", "verify", RUN]) == 1
    assert "cannot" in capsys.readouterr().err


@pytest.mark.parametrize(
    "command",
    [["audit"], ["audit", "verify"], ["audit", "verify", RUN, "--file", "x"], ["trace"]],
)
def test_cli_usage_errors(db_path, command):
    assert main(command) == TAMPERED_EXIT
    assert not db_path.exists()
