"""Stage protocol and RunContext (COMPONENT_DESIGN C4). Frozen after S0."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol, TypeVar

from pydantic import BaseModel

from contextproof_agent.config import Settings
from contextproof_agent.domain.models import Trigger
from contextproof_agent.forge.base import ForgePort
from contextproof_agent.model.provider import ModelProvider

if TYPE_CHECKING:
    from contextproof_agent.actions.gateway import ActionGateway
    from contextproof_agent.actions.inflight import InFlightRegistry
    from contextproof_agent.audit.log import AuditLog

OutputT = TypeVar("OutputT", bound=BaseModel)


@dataclass
class RunContext:
    run_id: str
    attempt_no: int
    trigger: Trigger
    settings: Settings
    forge: ForgePort
    classifier: ModelProvider
    verifier: ModelProvider
    gateway: ActionGateway
    inflight: InFlightRegistry
    audit: AuditLog
    verifier_independent: bool
    cost_usd: float = 0.0
    existing_repair_pr: str | None = None
    outputs: dict[str, BaseModel] = field(default_factory=dict)  # keyed by stage name

    def output(self, stage: str, model: type[OutputT]) -> OutputT:
        """Typed accessor for an earlier stage's output."""
        value = self.outputs[stage]
        if not isinstance(value, model):
            raise TypeError(f"{stage} output is {type(value).__name__}, not {model.__name__}")
        return value


class Stage(Protocol):
    """Satisfied by a stage module: `name` is the run state, `run` produces its checkpoint."""

    name: str

    async def run(self, ctx: RunContext) -> BaseModel: ...
