"""Action gateway: the only caller of forge write methods (API_CONTRACTS section 3).

Checks run in the order of section 3.1; the first failure stops the action. Every final
outcome, including blocks, is one `action.outcome` audit event.
"""

import asyncio
import sqlite3
from collections.abc import Sequence

from contextproof_agent.actions import reconcile, scope
from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.actions.scope import ActionParams, Refused, require
from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import Settings
from contextproof_agent.domain.errors import (
    ActionCancelled,
    KillSwitchEngaged,
    PolicyViolation,
    ShutdownCancelled,
)
from contextproof_agent.domain.models import (
    ActionOutcome,
    ActionProposal,
    ActionStatus,
    ActionType,
    PlanOutput,
    RepoRef,
    Snapshot,
    Trigger,
)
from contextproof_agent.forge.base import ForgePort
from contextproof_agent.security.outbound import scan_outbound
from contextproof_agent.store.actions import ActionRow, ActionStore
from contextproof_agent.store.control import ControlStore
from contextproof_agent.store.db import Hook
from contextproof_agent.store.jobs import Job, JobStore, idempotency_key, trigger_job_key

MS_PER_S = 1000
ACTION_CAPS = {
    ActionType.CREATE_REPAIR_BRANCH: 1,
    ActionType.OPEN_PULL_REQUEST: 1,
    ActionType.UPSERT_COMMENT: 1,
    ActionType.SET_STATUS: 4,
}
BRANCH_TAMPERED = "BRANCH_TAMPERED"


class GatewayHalted(ActionCancelled, KillSwitchEngaged):
    """The kill switch stopped an action. Callers may catch either name (KSD section 3)."""

    code = "KILL_SWITCH_ENGAGED"


def _scan(params: ActionParams, secrets: Sequence[str]) -> None:
    if isinstance(params, scope.BranchParams):
        files = scope.FILES.validate_json(params.files)  # decoded, so JSON escapes hide nothing
        texts = [params.branch, params.message, *files, *files.values()]
    else:
        texts = [value for value in params.model_dump().values() if isinstance(value, str)]
    kinds = sorted({kind for text in texts for kind in scan_outbound(text, secrets)})
    require(not kinds, f"OUTBOUND_SECRET: {', '.join(kinds)}")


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
        # ponytail: one lock for all actions (the worker is serial, ADR-014), so that a key
        # is never checked and sent twice at once. Per-key locks if workers ever multiply.
        self._lock = asyncio.Lock()

    async def execute(self, run_id: str, proposal: ActionProposal) -> ActionOutcome:
        """Raises `KillSwitchEngaged`, `ShutdownCancelled` or a forge error after recording."""
        async with self._lock:
            summary = {
                "idempotency_key": proposal.idempotency_key,
                "action_type": str(proposal.action_type),
            }
            await self._audit.append("policy", "action.proposed", summary, run_id)
            job = await self._require_job(run_id)
            state = await self._control.get()
            if state.kill_switch == "engaged":
                await self._refuse(job, proposal, "KILL_SWITCH", "blocked_kill_switch")
                raise GatewayHalted("forge_write", state.generation)
            row = await self._actions.get(proposal.idempotency_key)
            try:
                params = await self._check(job, proposal, row)
            except Refused as refused:
                return await self._refuse(job, proposal, refused.detail, refused.status)
            if row and row.status in reconcile.EFFECT_STATUSES:
                # Audited only: the executed row is never overwritten.
                skipped = reconcile.outcome_for(
                    proposal, "skipped_duplicate", "ALREADY_EXECUTED", row.forge_ref
                )
                return await self._audit_only(run_id, skipped)
            if row and reconcile.is_unresolved(row):
                settled = await self._settle(job, row)
                if settled.detail != reconcile.NO_EFFECT:
                    return settled
            return await self._dispatch(job, proposal, params)

    async def reconcile(self, idempotency_key: str) -> ActionOutcome:
        """Settle an unresolved row by reading the forge. Never writes to the forge."""
        async with self._lock:
            row = await self._actions.get(idempotency_key)
            if row is None:
                message = f"no action row for {idempotency_key}"
                raise PolicyViolation(message, idempotency_key=idempotency_key)
            if not reconcile.is_unresolved(row):
                return reconcile.stored_outcome(row)
            return await self._settle(await self._require_job(row.job_id), row)

    async def _require_job(self, run_id: str) -> Job:
        if job := await self._jobs.get(run_id):
            return job
        raise PolicyViolation(f"unknown run {run_id}", run_id=run_id)

    async def _check(
        self, job: Job, proposal: ActionProposal, row: ActionRow | None
    ) -> ActionParams:
        """Steps 2 to 6, and a key must keep its action type."""
        require(proposal.action_type in scope.PARAM_MODELS, "ACTION_NOT_ALLOWED")
        allowed = job.trigger.repo.full_name in self._settings.repo_allowlist
        require(allowed, "REPO_NOT_ALLOWED")
        used = await self._actions.count_for_caps(job.job_id, proposal.action_type)
        if row and row.job_id == job.job_id and row.status not in reconcile.UNCOUNTED_STATUSES:
            used -= 1  # a key never counts against itself
        require(used < ACTION_CAPS[proposal.action_type], "CAP_EXCEEDED")
        params = scope.parse_params(proposal)
        snapshot = await self._jobs.stage_output(job.job_id, "SNAPSHOTTING", Snapshot)
        plan = await self._jobs.stage_output(job.job_id, "PLANNING", PlanOutput)
        scope.check_scope(params, job.trigger, snapshot, plan)
        _scan(params, self._settings.secret_values())
        require(row is None or row.action_type == proposal.action_type, "KEY_REUSED")
        return params

    async def _refuse(
        self, job: Job, proposal: ActionProposal, detail: str, status: ActionStatus
    ) -> ActionOutcome:
        outcome = reconcile.outcome_for(proposal, status, detail)
        row = await self._actions.get(proposal.idempotency_key)
        # Never onto an effect or a sent row, and never for another action's key.
        writable = row is None or (
            row.action_type == proposal.action_type
            and row.status not in reconcile.EFFECT_STATUSES
            and not row.sent
        )
        if proposal.action_type not in scope.PARAM_MODELS or not writable:
            return await self._audit_only(job.job_id, outcome)
        # No params: a refused proposal may carry the secret it was refused for.
        await self._actions.mark_attempted(
            proposal.idempotency_key, job_id=job.job_id,
            action_type=proposal.action_type, params={},
        )  # fmt: skip
        return await self._finish(job.job_id, outcome)

    async def _dispatch(
        self, job: Job, proposal: ActionProposal, params: ActionParams
    ) -> ActionOutcome:
        try:
            forge_ref = await self._inflight.run(
                "forge_write", self._send(job, proposal, params), label=proposal.action_type
            )
        except ActionCancelled as cancelled:
            await self._record_cancel(job, proposal, cancelled)
            if isinstance(cancelled, ShutdownCancelled):
                raise
            raise GatewayHalted(cancelled.kind, cancelled.generation) from cancelled
        except Refused as refused:
            return await self._finish(
                job.job_id, reconcile.outcome_for(proposal, refused.status, refused.detail)
            )
        except Exception as err:
            # Code and status only: an adapter's message may quote untrusted content.
            code = getattr(err, "code", type(err).__name__)
            detail = f"{code} status={getattr(err, 'status', None)}"
            await self._finish(job.job_id, reconcile.outcome_for(proposal, "failed", detail))
            raise
        return await self._finish(
            job.job_id, reconcile.outcome_for(proposal, "executed", "", forge_ref)
        )

    async def _send(self, job: Job, proposal: ActionProposal, params: ActionParams) -> str | None:
        """The cancellable child: record, wait the grace period, re-check, send."""
        key = proposal.idempotency_key
        pending = {
            "idempotency_key": key,
            "action_type": proposal.action_type.value,
            "grace_ms": self._settings.action_grace_ms,
        }
        await self._attempt(job, proposal, self._event(job.job_id, "action.pending", pending))
        await asyncio.sleep(self._settings.action_grace_ms / MS_PER_S)
        if isinstance(params, scope.PullParams):
            await self._check_branch_ref(job.trigger, params.head)
        state = await self._control.get()
        if state.kill_switch == "engaged":
            raise GatewayHalted("forge_write", state.generation)
        await self._actions.mark_sent(key)
        return await self._call(job.trigger.repo, params)

    async def _attempt(self, job: Job, proposal: ActionProposal, hook: Hook | None = None) -> None:
        expected = reconcile.expected_content(proposal.action_type, proposal.params)
        await self._actions.mark_attempted(
            proposal.idempotency_key, job_id=job.job_id, action_type=proposal.action_type,
            params=proposal.params | expected, hook=hook,
        )  # fmt: skip

    async def _check_branch_ref(self, trigger: Trigger, branch: str) -> None:
        """REG SECF-06: the ref must still point at the commit the agent created."""
        key = idempotency_key(trigger_job_key(trigger), ActionType.CREATE_REPAIR_BRANCH, branch)
        created = await self._actions.get(key)
        if created is None or created.status not in reconcile.EFFECT_STATUSES:
            raise Refused("NO_REPAIR_BRANCH")
        if await self._forge.get_ref_sha(trigger.repo, branch) != created.forge_ref:
            raise Refused(BRANCH_TAMPERED, "failed")

    async def _call(self, repo: RepoRef, params: ActionParams) -> str | None:
        forge = self._forge
        match params:
            case scope.BranchParams():
                files = scope.FILES.validate_json(params.files)
                return await forge.create_repair_branch(
                    repo, params.branch, params.base_sha, files, params.message
                )
            case scope.PullParams():
                return await forge.open_pull_request(
                    repo, params.head, params.base, params.title, params.body
                )
            case scope.CommentParams():
                return await forge.upsert_comment(
                    repo, params.pr_number, params.marker, params.body
                )
            case scope.StatusParams():
                await forge.set_status(
                    repo, params.sha, params.context, params.state, params.description
                )
                return None

    async def _record_cancel(
        self, job: Job, proposal: ActionProposal, cancelled: ActionCancelled
    ) -> None:
        """Truthful outcome (KSD section 4): only an unsent action is `cancelled`."""
        key = proposal.idempotency_key
        reason = "SHUTDOWN" if isinstance(cancelled, ShutdownCancelled) else "KILL_SWITCH"
        row = await self._actions.get(key)
        if row is None or row.status != "attempted":  # refused before the child ever ran
            await self._attempt(job, proposal)
        if row is None or row.status != "attempted" or not row.sent:
            await self._finish(job.job_id, reconcile.outcome_for(proposal, "cancelled", reason))
            return
        await self._actions.mark_outcome(
            key, reconcile.outcome_for(proposal, "cancel_requested", reason)
        )
        requested = row.model_copy(update={"status": "cancel_requested"})
        settled = await reconcile.reconcile_row(
            self._inflight, self._forge, job.trigger.repo, requested,
            if_absent="cancelled_before_effect",
        )  # fmt: skip
        await self._finish(job.job_id, settled)

    async def _settle(self, job: Job, row: ActionRow) -> ActionOutcome:
        """Reconcile an earlier dispatch; `NO_EFFECT` means it may be sent again."""
        outcome = await reconcile.reconcile_row(
            self._inflight, self._forge, job.trigger.repo, row, if_absent="failed"
        )
        if reconcile.is_already_closed(row, outcome):
            return outcome
        return await self._finish(row.job_id, outcome)

    def _event(self, run_id: str, kind: str, payload: dict) -> Hook:
        def append(conn: sqlite3.Connection) -> None:
            self._audit.append_in(conn, "gateway", kind, payload, run_id)

        return append

    async def _finish(self, run_id: str, outcome: ActionOutcome) -> ActionOutcome:
        """Row and audit event commit together."""
        payload = outcome.model_dump(mode="json", warnings=False)
        hook = self._event(run_id, "action.outcome", payload)
        await self._actions.mark_outcome(outcome.idempotency_key, outcome, hook=hook)
        return outcome

    async def _audit_only(self, run_id: str, outcome: ActionOutcome) -> ActionOutcome:
        payload = outcome.model_dump(mode="json", warnings=False)
        await self._audit.append("gateway", "action.outcome", payload, run_id)
        return outcome
