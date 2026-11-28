"""Control watcher (ADR-017): carries a kill written by another process to running calls."""

import asyncio
import contextlib
import logging

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.store.control import ControlStore

POLL_INTERVAL_S = 0.25

logger = logging.getLogger(__name__)


class ControlWatcher:
    def __init__(
        self,
        control_store: ControlStore,
        inflight: InFlightRegistry,
        interval_s: float = POLL_INTERVAL_S,
    ) -> None:
        self._control = control_store
        self._inflight = inflight
        self._interval_s = interval_s
        self._seen = 0

    async def poll_once(self) -> int:
        """Cancel children for a newly engaged generation; return how many were cancelled."""
        state = await self._control.get()
        if state.kill_switch != "engaged" or state.generation <= self._seen:
            return 0
        self._seen = state.generation
        return self._inflight.cancel_all(state.generation)

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.poll_once()
            except Exception:  # a dead watcher would silently disable the CLI kill
                logger.exception("control watcher poll failed; retrying")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), self._interval_s)
