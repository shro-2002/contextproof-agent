"""Store helpers shared by the persistence tests."""

import hashlib
import json
import sqlite3

from contextproof_agent.runtime.state_machine import RunState
from contextproof_agent.store.jobs import JobStore

GENESIS_HASH = "0" * 64
TS = "2026-11-28T09:00:00Z"


def event_hash(prev_hash: str, fields: dict) -> str:
    """DATA_ARCHITECTURE section 2 chain formula."""
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(f"{prev_hash}\n{canonical}".encode()).hexdigest()


def append_linked(conn: sqlite3.Connection, payload: dict) -> int:
    """Append one hash-linked audit row inside the caller's transaction."""
    last = conn.execute("SELECT seq, hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
    seq, prev_hash = (last["seq"] + 1, last["hash"]) if last else (1, GENESIS_HASH)
    fields = {
        "seq": seq,
        "run_id": None,
        "ts": TS,
        "actor": "system",
        "type": "test.event",
        "payload": payload,
    }
    conn.execute(
        "INSERT INTO audit_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (seq, None, TS, "system", "test.event", json.dumps(payload), prev_hash,
         event_hash(prev_hash, fields)),
    )  # fmt: skip
    return seq


def assert_chain(rows: list[sqlite3.Row]) -> None:
    prev_hash = GENESIS_HASH
    for row in rows:
        fields = {key: row[key] for key in ("seq", "run_id", "ts", "actor", "type")}
        fields["payload"] = json.loads(row["payload_json"])
        assert row["prev_hash"] == prev_hash, f"chain broken at seq {row['seq']}"
        assert row["hash"] == event_hash(prev_hash, fields), f"bad hash at seq {row['seq']}"
        prev_hash = row["hash"]


async def drive(jobs: JobStore, job_id: str, *states: str) -> None:
    for state in states:
        await jobs.transition(job_id, RunState(state))
