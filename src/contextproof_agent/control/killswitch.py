"""Persistent kill switch (KILL_SWITCH_DESIGN section 3). No state is cached in memory."""

import asyncio
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from contextproof_agent.actions.inflight import InFlightRegistry, KillState
from contextproof_agent.audit.log import AuditLog
from contextproof_agent.domain.errors import PolicyViolation
from contextproof_agent.domain.models import Actor, ControlState
from contextproof_agent.store.control import ControlStore

MAX_REASON_CHARS = 200  # API_CONTRACTS section 3: control routes take 1..200

logger = logging.getLogger(__name__)


def _check_reason(reason: str) -> None:
    if not 1 <= len(reason) <= MAX_REASON_CHARS:
        message = f"reason must be 1 to {MAX_REASON_CHARS} characters, got {len(reason)}"
        raise PolicyViolation(message, length=len(reason))


def kill_state_reader(control_store: ControlStore) -> KillState:
    """The registry's view of the switch: one database read per call."""

    async def read() -> tuple[bool, int]:
        state = await control_store.get()
        return state.kill_switch == "engaged", state.generation

    return read


def close_admission_at_startup(control_store: ControlStore, inflight: InFlightRegistry) -> None:
    """Close the admission gate if the switch is already engaged (KILL_SWITCH_DESIGN 3a)."""
    # The composition root is synchronous but may be called inside a running event loop,
    # so this one read gets a loop of its own.
    with ThreadPoolExecutor(max_workers=1) as pool:
        state = pool.submit(asyncio.run, control_store.get()).result()
    if state.kill_switch == "engaged":
        inflight.cancel_all(state.generation)


class KillSwitch:
    def __init__(
        self, control_store: ControlStore, inflight: InFlightRegistry, audit: AuditLog
    ) -> None:
        self.control_store = control_store
        self.inflight = inflight
        self.audit = audit

    async def engaged(self) -> bool:
        return (await self.control_store.get()).kill_switch == "engaged"

    async def engage(self, reason: str, by: Literal["operator", "breaker"]) -> int:
        """Persist first, then cancel in-flight children. Returns the new generation."""
        _check_reason(reason)

        def record(conn: sqlite3.Connection) -> None:
            try:
                self._audit_in(conn, by, "control.kill_engaged", reason)
            except Exception:
                # Stopping beats recording (COMPONENT_DESIGN C11). If SQLite already
                # rolled the transaction back, the commit fails and engage raises.
                logger.exception("kill switch engaging, but the audit append failed")

        generation = await self.control_store.engage(reason, by, hook=record)
        self.inflight.cancel_all(generation)
        return generation

    async def release(self, reason: str, by: Literal["operator"]) -> ControlState:
        """Release; halted runs stay halted (ADR-012). Unaudited release is rolled back."""
        _check_reason(reason)

        def record(conn: sqlite3.Connection) -> None:
            self._audit_in(conn, by, "control.kill_released", reason)

        state = await self.control_store.release(reason, by, hook=record)
        self.inflight.reopen()
        return state

    def _audit_in(self, conn: sqlite3.Connection, actor: Actor, event: str, reason: str) -> None:
        row = conn.execute("SELECT generation FROM control_state WHERE id = 1").fetchone()
        payload = {"reason": reason, "generation": row["generation"]}
        self.audit.append_in(conn, actor, event, payload)
