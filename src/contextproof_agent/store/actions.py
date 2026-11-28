"""Action rows (DATA_ARCHITECTURE section 2, API_CONTRACTS section 3.1).

A row recording a real effect (`executed`, `executed_before_cancel`) is immutable.
A row whose request may have left the process (`sent` and not yet resolved) cannot be
retaken, and a sent row can never be recorded as "nothing was sent".
"""

import hashlib
import json
import sqlite3
from collections.abc import Mapping

from contextproof_agent.domain.errors import PolicyViolation
from contextproof_agent.domain.models import ActionOutcome, ActionType, FrozenModel
from contextproof_agent.store.db import Database, Hook

MAX_STORED_VALUE_BYTES = 64 * 1024
_HAS_EFFECT = "('executed', 'executed_before_cancel')"
_UNCOUNTED = "('blocked_policy', 'blocked_kill_switch', 'skipped_duplicate')"
# API 3.1 step 7: these are reconciled before anything is executed again.
_UNRESOLVED = "('attempted', 'cancel_requested', 'cancel_outcome_unknown')"
_CLAIMS_NOTHING_SENT = frozenset(
    {"cancelled", "blocked_policy", "blocked_kill_switch", "skipped_duplicate"}
)


class ActionRow(FrozenModel):
    idempotency_key: str
    job_id: str
    action_type: ActionType
    params: dict[str, str | int | dict]
    status: str
    sent: bool
    detail: str
    forge_ref: str | None
    attempted_at: str
    finished_at: str | None


def _compact(value: str | int) -> str | int | dict:
    if not isinstance(value, str) or len(value.encode()) <= MAX_STORED_VALUE_BYTES:
        return value
    encoded = value.encode()
    return {"sha256": hashlib.sha256(encoded).hexdigest(), "length": len(encoded)}


def _params_json(params: Mapping[str, str | int]) -> str:
    return json.dumps({name: _compact(value) for name, value in params.items()}, sort_keys=True)


class ActionStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def get(self, key: str) -> ActionRow | None:
        query = "SELECT * FROM actions WHERE idempotency_key = ?"
        row = await self.db.read(lambda c: c.execute(query, (key,)).fetchone())
        if row is None:
            return None
        fields = dict(row)
        fields["params"] = json.loads(fields.pop("params_json"))
        return ActionRow(**fields)

    async def mark_attempted(
        self,
        key: str,
        *,
        job_id: str,
        action_type: ActionType,
        params: Mapping[str, str | int],
        hook: Hook | None = None,
    ) -> None:
        """Create the row, or retake it for a new try; `sent` starts false again."""
        await self._change(
            key,
            "INSERT INTO actions (idempotency_key, job_id, action_type, params_json, status,"
            " attempted_at) VALUES (?, ?, ?, ?, 'attempted', ?)"
            " ON CONFLICT (idempotency_key) DO UPDATE SET job_id = excluded.job_id,"
            " params_json = excluded.params_json, status = 'attempted', sent = 0, detail = '',"
            " forge_ref = NULL, attempted_at = excluded.attempted_at, finished_at = NULL"
            f" WHERE actions.status NOT IN {_HAS_EFFECT}"
            f" AND NOT (actions.sent = 1 AND actions.status IN {_UNRESOLVED})",
            (key, job_id, action_type, _params_json(params), self.db.now()),
            hook,
        )

    async def mark_sent(self, key: str, *, hook: Hook | None = None) -> None:
        """Written immediately before the forge call."""
        await self._change(
            key,
            "UPDATE actions SET sent = 1 WHERE idempotency_key = ? AND status = 'attempted'",
            (key,),
            hook,
        )

    async def mark_outcome(
        self, key: str, outcome: ActionOutcome, *, hook: Hook | None = None
    ) -> None:
        pending = outcome.status == "cancel_requested"
        unsent_only = " AND sent = 0" if outcome.status in _CLAIMS_NOTHING_SENT else ""
        await self._change(
            key,
            "UPDATE actions SET status = ?, detail = ?, forge_ref = ?, finished_at = ?"
            f" WHERE idempotency_key = ? AND status NOT IN {_HAS_EFFECT}{unsent_only}",
            (outcome.status, outcome.detail, outcome.forge_ref,
             None if pending else self.db.now(), key),
            hook,
        )  # fmt: skip

    async def count_for_caps(self, run_id: str, action_type: ActionType) -> int:
        """Distinct keys of the run that reached `attempted` (every status but blocks and skips)."""
        query = (
            "SELECT COUNT(*) FROM actions WHERE job_id = ? AND action_type = ?"
            f" AND status NOT IN {_UNCOUNTED}"
        )
        row = await self.db.read(lambda c: c.execute(query, (run_id, action_type)).fetchone())
        return row[0]

    async def _change(self, key: str, query: str, params: tuple, hook: Hook | None) -> None:
        def op(conn: sqlite3.Connection) -> None:
            if conn.execute(query, params).rowcount != 1:
                message = f"action {key} is missing or in a state that cannot change this way"
                raise PolicyViolation(message, idempotency_key=key)
            if hook:
                hook(conn)

        await self.db.write(op)
