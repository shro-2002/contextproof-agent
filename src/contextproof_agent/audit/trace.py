"""Trace export and line-to-line file verification (DATA_ARCHITECTURE section 5)."""

import json
import re
from functools import partial
from pathlib import Path

from contextproof_agent.audit.log import (
    GENESIS_HASH,
    HASHED_FIELDS,
    VerifyReport,
    canonical_json,
    event_hash,
    event_record,
    read_sync,
    run_events,
)
from contextproof_agent.domain.errors import PolicyViolation
from contextproof_agent.domain.models import AuditEvent
from contextproof_agent.store.db import Database

# The run id becomes a file name.
RUN_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")


def export_trace(db: Database, run_id: str, out_dir: Path) -> Path:
    """Write the run's contiguous event range to `<out_dir>/<run_id>.jsonl`.

    The worker calls this when a run becomes terminal.
    """
    if not RUN_ID_PATTERN.fullmatch(run_id):
        raise PolicyViolation("invalid run id", run_id=run_id)
    rows = read_sync(db, partial(run_events, run_id=run_id))
    if not rows:
        raise PolicyViolation(f"no audit events for run {run_id}", run_id=run_id)
    text = "".join(f"{canonical_json(event_record(row))}\n" for row in rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{run_id}.jsonl"
    unfinished = out_dir / f"{run_id}.jsonl.tmp"
    unfinished.write_text(text, encoding="utf-8", newline="")
    unfinished.replace(path)  # readers never see a partial trace
    return path


def _parse_line(line: bytes) -> dict | None:
    """The line as an event record, only if it is byte for byte what an export writes."""
    try:
        text = line.removesuffix(b"\n").removesuffix(b"\r").decode("utf-8")
        record = json.loads(text)
        # Catches duplicate keys and any other edit that parses to the same values.
        if canonical_json(record) != text:
            return None
        AuditEvent.model_validate(record)
    except (ValueError, TypeError, RecursionError):
        return None
    return record


def _follows(record: dict, previous_hash: str | None) -> bool:
    """`previous_hash` is None on the first line: nothing precedes it in the file."""
    if previous_hash is None:
        # Only the very first event of a chain links to the genesis hash.
        if (record["seq"] == 1) != (record["prev_hash"] == GENESIS_HASH):
            return False
    elif record["prev_hash"] != previous_hash:
        return False
    fields = {name: record[name] for name in (*HASHED_FIELDS, "payload")}
    return record["hash"] == event_hash(record["prev_hash"], fields)


def verify_file(path: Path) -> VerifyReport:
    """Every hash recomputes and every line links to the one before it.

    Lines cut from either end of a file cannot be detected from the file alone.
    """
    previous_hash = None
    count = 0
    with path.open("rb") as stream:  # binary: only "\n" ends a line
        for number, line in enumerate(stream, start=1):
            record = _parse_line(line)
            if record is None or not _follows(record, previous_hash):
                return VerifyReport(ok=False, events=count, first_bad_line=number)
            previous_hash = record["hash"]
            count = number
    if count == 0:
        return VerifyReport(ok=False, first_bad_line=1)
    return VerifyReport(ok=True, events=count)
