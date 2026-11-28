"""Kill-switch state (single row). Every read goes to the database."""

import sqlite3

from contextproof_agent.domain.models import ControlState
from contextproof_agent.store.db import Database, Hook

_SELECT = (
    "SELECT kill_switch, generation, reason, changed_at, changed_by FROM control_state WHERE id = 1"
)


def _state(conn: sqlite3.Connection) -> ControlState:
    return ControlState(**dict(conn.execute(_SELECT).fetchone()))


class ControlStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def get(self) -> ControlState:
        return await self.db.read(_state)

    async def engage(self, reason: str, by: str, hook: Hook | None = None) -> int:
        """Engage and return the new generation, incremented in the same transaction."""
        change = "kill_switch = 'engaged', generation = generation + 1"
        return (await self._set(change, (reason, by), hook)).generation

    async def release(self, reason: str, by: str, hook: Hook | None = None) -> ControlState:
        return await self._set("kill_switch = 'released'", (reason, by), hook)

    async def _set(self, change: str, who: tuple[str, str], hook: Hook | None) -> ControlState:
        query = (
            f"UPDATE control_state SET {change}, reason = ?, changed_by = ?, changed_at = ?"
            " WHERE id = 1"
        )

        def op(conn: sqlite3.Connection) -> ControlState:
            conn.execute(query, (*who, self.db.now()))
            if hook:
                hook(conn)
            return _state(conn)

        return await self.db.write(op)
