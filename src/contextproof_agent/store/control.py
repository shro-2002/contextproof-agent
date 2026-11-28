"""Control state. WP-01 stub (always released); owner WP-02."""

from contextproof_agent.domain.models import ControlState
from contextproof_agent.store.db import Database


class ControlStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def get(self) -> ControlState:
        return ControlState(
            kill_switch="released",
            generation=0,
            reason=None,
            changed_at=self.db.now(),
            changed_by="startup",
        )
