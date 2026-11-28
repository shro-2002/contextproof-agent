"""Action gateway: the only caller of forge write methods. WP-01 stub; owner WP-10.

The stub performs audit plus the forge call. It runs NONE of the API section 3.1 checks.
"""

import json

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import Settings
from contextproof_agent.domain.errors import PolicyViolation
from contextproof_agent.domain.models import ActionOutcome, ActionProposal, ActionType, RepoRef
from contextproof_agent.forge.base import ForgePort
from contextproof_agent.store.actions import ActionStore
from contextproof_agent.store.control import ControlStore
from contextproof_agent.store.jobs import JobStore


class ActionGateway:
    def __init__(
        self,
        forge: ForgePort,
        action_store: ActionStore,
        control_store: ControlStore,
        audit: AuditLog,
        settings: Settings,
        inflight: InFlightRegistry,
    ) -> None:
        self._forge = forge
        self._actions = action_store
        self._control = control_store
        self._audit = audit
        self._settings = settings
        self._inflight = inflight
        self._jobs = JobStore(action_store.db)

    async def execute(self, run_id: str, proposal: ActionProposal) -> ActionOutcome:
        summary = {
            "idempotency_key": proposal.idempotency_key,
            "action_type": proposal.action_type.value,
        }
        await self._audit.append("policy", "action.proposed", summary, run_id)
        job = await self._jobs.get(run_id)
        if job is None:
            raise PolicyViolation(f"unknown run {run_id}", run_id=run_id)
        forge_ref = await self._inflight.run(
            "forge_write", self._call(job.trigger.repo, proposal), label=proposal.action_type
        )
        outcome = ActionOutcome(
            idempotency_key=proposal.idempotency_key,
            action_type=proposal.action_type,
            status="executed",
            detail="",
            forge_ref=forge_ref,
        )
        await self._audit.append(
            "gateway", "action.outcome", outcome.model_dump(mode="json"), run_id
        )
        return outcome

    async def reconcile(self, idempotency_key: str) -> ActionOutcome:
        raise NotImplementedError("reconciliation arrives with WP-10")

    async def _call(self, repo: RepoRef, proposal: ActionProposal) -> str | None:
        params = proposal.params
        match proposal.action_type:
            case ActionType.CREATE_REPAIR_BRANCH:
                return await self._forge.create_repair_branch(
                    repo,
                    params["branch"],
                    params["base_sha"],
                    json.loads(params["files"]),
                    params["message"],
                )
            case ActionType.OPEN_PULL_REQUEST:
                return await self._forge.open_pull_request(
                    repo, params["head"], params["base"], params["title"], params["body"]
                )
            case ActionType.UPSERT_COMMENT:
                return await self._forge.upsert_comment(
                    repo, params["pr_number"], params["marker"], params["body"]
                )
            case ActionType.SET_STATUS:
                await self._forge.set_status(
                    repo, params["sha"], params["context"], params["state"], params["description"]
                )
                return None
