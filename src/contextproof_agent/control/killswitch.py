"""Kill switch. WP-01 stub (always released); owner WP-09."""

from typing import Literal

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.audit.log import AuditLog
from contextproof_agent.domain.models import ControlState
from contextproof_agent.store.control import ControlStore

NOT_BUILT = "kill switch engage and release arrive with WP-09"


class KillSwitch:
    def __init__(
        self, control_store: ControlStore, inflight: InFlightRegistry, audit: AuditLog
    ) -> None:
        self.control_store = control_store
        self.inflight = inflight
        self.audit = audit

    async def engaged(self) -> bool:
        return False

    async def engage(self, reason: str, by: Literal["operator", "breaker"]) -> int:
        raise NotImplementedError(NOT_BUILT)

    async def release(self, reason: str, by: Literal["operator"]) -> ControlState:
        raise NotImplementedError(NOT_BUILT)
