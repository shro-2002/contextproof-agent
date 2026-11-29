"""A database as it was written before `model_calls.dispatched` (ADR-025)."""

import re
import sqlite3
from pathlib import Path

from contextproof_agent.store.migrate import SCHEMA_PATH

OLD_COLUMNS = (
    "call_id, job_id, role, provider, model, request_hash, input_tokens, output_tokens,"
    " cost_usd, outcome, started_at, finished_at"
)
TS = "2026-11-29T08:00:00Z"
LEGACY_CALLS = (
    ("call_held", "reserved", 0, 0, 0.16, None),
    ("call_ok", "ok", 100, 20, 0.03, TS),
    ("call_kept", "permanent_error", 0, 0, 0.05, TS),
)


def _old_schema() -> str:
    script = SCHEMA_PATH.read_text(encoding="utf-8")
    # Drop the new column and the comma that precedes it.
    return re.sub(r",\s*\n\s*dispatched\s+INTEGER[^\n]*", "", script)


def make_legacy_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(_old_schema())
        conn.execute("INSERT INTO schema_version (version) VALUES (1)")
        conn.execute(
            "INSERT INTO control_state VALUES (1, 'released', 0, NULL, ?, 'startup')", (TS,)
        )
        conn.execute(
            "INSERT INTO jobs (job_id, job_key, repo, pr_number, trigger_json, state,"
            " created_at, updated_at) VALUES ('run_old', 'k', 'local/demo-repo', 1, '{}',"
            " 'DONE', ?, ?)",
            (TS, TS),
        )
        for call_id, outcome, inputs, outputs, cost, finished in LEGACY_CALLS:
            conn.execute(
                f"INSERT INTO model_calls ({OLD_COLUMNS}) VALUES (?, 'run_old', 'classify',"
                " 'anthropic', 'claude-sonnet-5-5', 'h', ?, ?, ?, ?, ?, ?)",
                (call_id, inputs, outputs, cost, outcome, TS, finished),
            )
        conn.commit()
    finally:
        conn.close()
