"""Audit log. WP-01 in-memory stub; owner WP-08.

Events are not persisted and not hash chained yet: both hashes are zero placeholders.
"""

import asyncio
import sqlite3
from collections.abc import Sequence

from contextproof_agent.domain.models import Actor, AuditEvent
from contextproof_agent.store.db import Database

UNCHAINED_HASH = "0" * 64
ANCHOR_CHARS = 12


class AuditLog:
    def __init__(self, db: Database, secrets: Sequence[str] = ()) -> None:
        self.db = db
        self.secrets = tuple(secrets)
        self.events: list[AuditEvent] = []
        self._subscribers: list[asyncio.Queue[AuditEvent]] = []

    def append_in(
        self,
        conn: sqlite3.Connection | None,
        actor: Actor,
        type: str,
        payload: dict,
        run_id: str | None = None,
    ) -> AuditEvent:
        event = AuditEvent(
            seq=len(self.events) + 1, run_id=run_id, ts=self.db.now(), actor=actor,
            type=type, payload=payload, prev_hash=UNCHAINED_HASH, hash=UNCHAINED_HASH,
        )  # fmt: skip
        self.events.append(event)
        for queue in self._subscribers:
            queue.put_nowait(event)
        return event

    async def append(
        self, actor: Actor, type: str, payload: dict, run_id: str | None = None
    ) -> AuditEvent:
        return self.append_in(None, actor, type, payload, run_id)

    async def anchor(self, run_id: str) -> str:
        return UNCHAINED_HASH[:ANCHOR_CHARS]

    def subscribe(self) -> asyncio.Queue[AuditEvent]:
        queue: asyncio.Queue[AuditEvent] = asyncio.Queue()
        self._subscribers.append(queue)
        return queue
