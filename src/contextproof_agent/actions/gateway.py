"""Action gateway: the only caller of forge write methods (API_CONTRACTS section 3).

Checks run in the order of section 3.1; the first failure stops the action. Every final
outcome, including blocks, is one `action.outcome` audit event.
"""

import asyncio
import re
import sqlite3
from collections.abc import Sequence
from difflib import SequenceMatcher
from typing import Literal

from pydantic import TypeAdapter, ValidationError

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.actions.reconcile import NO_EFFECT, expected_content, reconcile_row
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
    FrozenModel,
    RepoRef,
    Snapshot,
    Trigger,
)
from contextproof_agent.forge.base import ForgePort
from contextproof_agent.pipeline.report import STATUS_CONTEXTS, SUMMARY_MARKER
from contextproof_agent.security.outbound import scan_outbound
from contextproof_agent.store.actions import ActionRow, ActionStore
from contextproof_agent.store.control import ControlStore
from contextproof_agent.store.db import Hook
from contextproof_agent.store.jobs import Job, JobStore, idempotency_key, trigger_job_key

BRANCH_PATTERN = re.compile(r"contextproof/repair/pr-[0-9]{1,8}-[0-9a-f]{7}")
AGENT_REF_PREFIX = "contextproof/"
SHORT_SHA_CHARS = 7
MAX_REPAIR_FILES = 5
MAX_DESCRIPTION_CHARS = 140
WORKFLOW_DIR = ".github/workflows/"
POLICY_PATH = ".contextproof/policy.yml"
MS_PER_S = 1000
ACTION_CAPS = {
    ActionType.CREATE_REPAIR_BRANCH: 1,
    ActionType.OPEN_PULL_REQUEST: 1,
    ActionType.UPSERT_COMMENT: 1,
    ActionType.SET_STATUS: 4,
}
BRANCH_TAMPERED = "BRANCH_TAMPERED"
EFFECT_STATUSES = frozenset({"executed", "executed_before_cancel"})
UNRESOLVED_STATUSES = frozenset({"attempted", "cancel_requested", "cancel_outcome_unknown"})
UNCOUNTED_STATUSES = frozenset({"blocked_policy", "blocked_kill_switch", "skipped_duplicate"})
FILES: TypeAdapter[dict[str, str]] = TypeAdapter(dict[str, str])
SCOPE: TypeAdapter[dict[str, list[tuple[int, int]]]] = TypeAdapter(dict[str, list[tuple[int, int]]])


class BranchParams(FrozenModel):
    branch: str
    base_sha: str
    files: str
    message: str
    scope: str


class PullParams(FrozenModel):
    head: str
    base: str
    title: str
    body: str


class CommentParams(FrozenModel):
    pr_number: int
    marker: str
    body: str


class StatusParams(FrozenModel):
    sha: str
    context: str
    state: Literal["success", "failure", "pending", "error"]
    description: str


ActionParams = BranchParams | PullParams | CommentParams | StatusParams
PARAM_MODELS: dict[ActionType, type[ActionParams]] = {
    ActionType.CREATE_REPAIR_BRANCH: BranchParams,
    ActionType.OPEN_PULL_REQUEST: PullParams,
    ActionType.UPSERT_COMMENT: CommentParams,
    ActionType.SET_STATUS: StatusParams,
}


class GatewayHalted(ActionCancelled, KillSwitchEngaged):
    """The kill switch stopped an action. Callers may catch either name (KSD section 3)."""

    code = "KILL_SWITCH_ENGAGED"


class _Refused(Exception):
    def __init__(self, detail: str, status: ActionStatus = "blocked_policy") -> None:
        super().__init__(detail)
        self.detail = detail
        self.status: ActionStatus = status


def _require(condition: bool, rule: str) -> None:
    if not condition:
        raise _Refused(rule)


def _parse(proposal: ActionProposal) -> ActionParams:
    model = PARAM_MODELS[proposal.action_type]
    try:
        return model.model_validate(proposal.params, strict=True)
    except ValidationError as err:
        # Unknown names come from the proposal, so they are not copied into the record.
        names = {str(error["loc"][0]) for error in err.errors()}
        known = sorted({n if n in model.model_fields else "unknown param" for n in names})
        raise _Refused(f"PARAM_TYPE: {', '.join(known)}") from err


def _json_object[T](adapter: TypeAdapter[T], raw: str, rule: str) -> T:
    try:
        return adapter.validate_json(raw, strict=True)
    except ValidationError as err:
        raise _Refused(rule) from err


def _changes_within(head: str, new: str, ranges: Sequence[tuple[int, int]]) -> bool:
    """Every changed head line is in a range; an insertion needs both neighbours in one."""
    old_lines, new_lines = head.split("\n"), new.split("\n")  # numbered as extraction does
    matcher = SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    for tag, first, after, _, _ in matcher.get_opcodes():
        if tag == "equal":
            continue
        touched = range(first + 1, after + 1) if after > first else (first, first + 1)
        if not all(any(low <= line <= high for low, high in ranges) for line in touched):
            return False
    return True


def planned_branch(trigger: Trigger) -> str:
    return f"contextproof/repair/pr-{trigger.pr_number}-{trigger.head_sha[:SHORT_SHA_CHARS]}"


def _check_branch(params: BranchParams, trigger: Trigger, head_files: dict[str, str]) -> None:
    _require(BRANCH_PATTERN.fullmatch(params.branch) is not None, "BRANCH_NAME")
    _require(params.base_sha == trigger.head_sha, "BASE_SHA")
    _require(not trigger.is_fork, "FORK")
    files = _json_object(FILES, params.files, "FILES_NOT_OBJECT")
    scope = _json_object(SCOPE, params.scope, "SCOPE_NOT_OBJECT")
    _require(len(files) <= MAX_REPAIR_FILES, "FILE_COUNT")
    _require(files.keys() == scope.keys(), "SCOPE_KEYS")
    for path, content in files.items():
        lowered = path.lower()
        forbidden = lowered.startswith(WORKFLOW_DIR) or lowered == POLICY_PATH
        _require(not forbidden, "PATH_FORBIDDEN")
        # The snapshot holds regular blobs only, so a symlink is never in this set.
        _require(path in head_files, "NOT_INSTRUCTION_FILE")
        _require(all(1 <= low <= high for low, high in scope[path]), "SCOPE_RANGE")
        _require(_changes_within(head_files[path], content, scope[path]), "LINE_OUT_OF_SCOPE")


def _check_target(params: PullParams | CommentParams | StatusParams, trigger: Trigger) -> None:
    match params:
        case PullParams():
            _require(not trigger.is_fork, "FORK")
            _require(not trigger.head_ref.startswith(AGENT_REF_PREFIX), "SELF_TRIGGER")
            _require(params.head == planned_branch(trigger), "HEAD_NOT_PLANNED")
            _require(params.base == trigger.head_ref, "WRONG_BASE")
        case CommentParams():
            _require(params.pr_number == trigger.pr_number, "PR_NUMBER")
            _require(params.marker == SUMMARY_MARKER, "COMMENT_MARKER")
        case StatusParams():
            _require(params.sha == trigger.head_sha, "STATUS_SHA")
            _require(params.context in STATUS_CONTEXTS, "STATUS_CONTEXT")
            _require(len(params.description) <= MAX_DESCRIPTION_CHARS, "DESCRIPTION_LENGTH")


def _scan(params: ActionParams, secrets: Sequence[str]) -> None:
    if isinstance(params, BranchParams):
        files = FILES.validate_json(params.files)  # decoded, so JSON escapes hide nothing
        texts = [params.branch, params.message, *files, *files.values()]
    else:
        texts = [value for value in params.model_dump().values() if isinstance(value, str)]
    kinds = sorted({kind for text in texts for kind in scan_outbound(text, secrets)})
    _require(not kinds, f"OUTBOUND_SECRET: {', '.join(kinds)}")


def _outcome(
    proposal: ActionProposal, status: ActionStatus, detail: str, forge_ref: str | None = None
) -> ActionOutcome:
    # Unvalidated so that a refused, unknown action type can still be recorded.
    return ActionOutcome.model_construct(
        idempotency_key=proposal.idempotency_key, action_type=proposal.action_type,
        status=status, detail=detail, forge_ref=forge_ref,
    )  # fmt: skip


def _is_unresolved(row: ActionRow) -> bool:
    """API 3.1 step 7: reconcile before anything is executed again."""
    return row.status not in EFFECT_STATUSES and (row.sent or row.status in UNRESOLVED_STATUSES)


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
            except _Refused as refused:
                return await self._refuse(job, proposal, refused.detail, refused.status)
            if row and row.status in EFFECT_STATUSES:
                # Audited only: the executed row is never overwritten.
                skipped = _outcome(proposal, "skipped_duplicate", "ALREADY_EXECUTED", row.forge_ref)
                return await self._audit_only(run_id, skipped)
            if row and _is_unresolved(row):
                settled = await self._settle(job, row)
                if settled.detail != NO_EFFECT:
                    return settled
            return await self._dispatch(job, proposal, params)

    async def reconcile(self, idempotency_key: str) -> ActionOutcome:
        """Settle an unresolved row by reading the forge. Never writes to the forge."""
        async with self._lock:
            row = await self._actions.get(idempotency_key)
            if row is None:
                message = f"no action row for {idempotency_key}"
                raise PolicyViolation(message, idempotency_key=idempotency_key)
            if not _is_unresolved(row):
                fields = row.model_dump(include=set(ActionOutcome.model_fields))
                return ActionOutcome(**fields)
            return await self._settle(await self._require_job(row.job_id), row)

    async def _require_job(self, run_id: str) -> Job:
        if job := await self._jobs.get(run_id):
            return job
        raise PolicyViolation(f"unknown run {run_id}", run_id=run_id)

    async def _check(
        self, job: Job, proposal: ActionProposal, row: ActionRow | None
    ) -> ActionParams:
        """Steps 2 to 6, and a key must keep its action type."""
        _require(proposal.action_type in PARAM_MODELS, "ACTION_NOT_ALLOWED")
        allowed = job.trigger.repo.full_name in self._settings.repo_allowlist
        _require(allowed, "REPO_NOT_ALLOWED")
        used = await self._actions.count_for_caps(job.job_id, proposal.action_type)
        if row and row.job_id == job.job_id and row.status not in UNCOUNTED_STATUSES:
            used -= 1  # a key never counts against itself
        _require(used < ACTION_CAPS[proposal.action_type], "CAP_EXCEEDED")
        params = _parse(proposal)
        if isinstance(params, BranchParams):
            snapshot = await self._jobs.stage_output(job.job_id, "SNAPSHOTTING", Snapshot)
            if snapshot is None:
                raise _Refused("NO_SNAPSHOT")
            _check_branch(params, job.trigger, snapshot.instruction_files_head)
        else:
            _check_target(params, job.trigger)
        _scan(params, self._settings.secret_values())
        _require(row is None or row.action_type == proposal.action_type, "KEY_REUSED")
        return params

    async def _refuse(
        self, job: Job, proposal: ActionProposal, detail: str, status: ActionStatus
    ) -> ActionOutcome:
        outcome = _outcome(proposal, status, detail)
        row = await self._actions.get(proposal.idempotency_key)
        # Never onto an effect or a sent row, and never for another action's key.
        writable = row is None or (
            row.action_type == proposal.action_type
            and row.status not in EFFECT_STATUSES
            and not row.sent
        )
        if proposal.action_type not in PARAM_MODELS or not writable:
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
        except _Refused as refused:
            return await self._finish(
                job.job_id, _outcome(proposal, refused.status, refused.detail)
            )
        except Exception as err:
            # Code and status only: an adapter's message may quote untrusted content.
            code = getattr(err, "code", type(err).__name__)
            detail = f"{code} status={getattr(err, 'status', None)}"
            await self._finish(job.job_id, _outcome(proposal, "failed", detail))
            raise
        return await self._finish(job.job_id, _outcome(proposal, "executed", "", forge_ref))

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
        if isinstance(params, PullParams):
            await self._check_branch_ref(job.trigger, params.head)
        state = await self._control.get()
        if state.kill_switch == "engaged":
            raise GatewayHalted("forge_write", state.generation)
        await self._actions.mark_sent(key)
        return await self._call(job.trigger.repo, params)

    async def _attempt(self, job: Job, proposal: ActionProposal, hook: Hook | None = None) -> None:
        expected = expected_content(proposal.action_type, proposal.params)
        await self._actions.mark_attempted(
            proposal.idempotency_key, job_id=job.job_id, action_type=proposal.action_type,
            params=proposal.params | expected, hook=hook,
        )  # fmt: skip

    async def _check_branch_ref(self, trigger: Trigger, branch: str) -> None:
        """REG SECF-06: the ref must still point at the commit the agent created."""
        key = idempotency_key(trigger_job_key(trigger), ActionType.CREATE_REPAIR_BRANCH, branch)
        created = await self._actions.get(key)
        if created is None or created.status not in EFFECT_STATUSES:
            raise _Refused("NO_REPAIR_BRANCH")
        if await self._forge.get_ref_sha(trigger.repo, branch) != created.forge_ref:
            raise _Refused(BRANCH_TAMPERED, "failed")

    async def _call(self, repo: RepoRef, params: ActionParams) -> str | None:
        forge = self._forge
        match params:
            case BranchParams():
                files = FILES.validate_json(params.files)
                return await forge.create_repair_branch(
                    repo, params.branch, params.base_sha, files, params.message
                )
            case PullParams():
                return await forge.open_pull_request(
                    repo, params.head, params.base, params.title, params.body
                )
            case CommentParams():
                return await forge.upsert_comment(
                    repo, params.pr_number, params.marker, params.body
                )
            case StatusParams():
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
            await self._finish(job.job_id, _outcome(proposal, "cancelled", reason))
            return
        await self._actions.mark_outcome(key, _outcome(proposal, "cancel_requested", reason))
        requested = row.model_copy(update={"status": "cancel_requested"})
        settled = await reconcile_row(
            self._inflight, self._forge, job.trigger.repo, requested,
            if_absent="cancelled_before_effect",
        )  # fmt: skip
        await self._finish(job.job_id, settled)

    async def _settle(self, job: Job, row: ActionRow) -> ActionOutcome:
        """Reconcile an earlier dispatch; `NO_EFFECT` means it may be sent again."""
        outcome = await reconcile_row(
            self._inflight, self._forge, job.trigger.repo, row, if_absent="failed"
        )
        already_closed = (row.status, row.detail) == ("failed", NO_EFFECT)
        if already_closed and outcome.detail == NO_EFFECT:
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
