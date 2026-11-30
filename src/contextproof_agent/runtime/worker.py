"""Worker (AGENT_STATE_MACHINE sections 3, 4 and 6): one job at a time, from its checkpoints."""

import asyncio
import contextlib
import logging
import math
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta

from pydantic import BaseModel

from contextproof_agent.control.killswitch import KillSwitch
from contextproof_agent.domain.errors import (
    ActionCancelled,
    ForgeRetryableError,
    KillSwitchEngaged,
    ModelError,
    ShutdownCancelled,
)
from contextproof_agent.domain.models import (
    ActionOutcome,
    ActionProposal,
    ActionType,
    ActOutput,
    ClassifyStageOutput,
    EvidenceBundle,
    ExtractOutput,
    PlanOutput,
    Snapshot,
    VerifyStageOutput,
)
from contextproof_agent.model.ledger import DATE_CHARS, DAY_SPEND, RUN_SPEND
from contextproof_agent.pipeline import classify
from contextproof_agent.pipeline.report import CONTENT_KEY_CHARS, STATUS_CONTEXTS
from contextproof_agent.pipeline.verify import FLAGGED_LABELS
from contextproof_agent.runtime.retry import RetryPolicy, degraded_reason, failure_reason
from contextproof_agent.runtime.stages import RunContext, Stage
from contextproof_agent.runtime.state_machine import STAGE_STATES, TERMINAL_STATES, RunState
from contextproof_agent.store.db import Database
from contextproof_agent.store.jobs import Job, JobStore, idempotency_key

IDLE_POLL_S = 0.25
RUN_TIMEOUT_S = 15 * 60
# ASM section 2. PLANNING runs on the event loop and cannot be interrupted, so it is untimed.
STAGE_TIMEOUT_S = {RunState.SNAPSHOTTING: 60, RunState.EXTRACTING: 60, RunState.EVIDENCE: 60}
FORGE_READ_STAGES = (RunState.SNAPSHOTTING, RunState.EVIDENCE)
MODEL_STAGES = (RunState.CLASSIFYING, RunState.VERIFYING)
WRITE_STAGES = (RunState.ACTING, RunState.REPORTING)
OUTPUT_MODELS: dict[str, type[BaseModel]] = dict(
    zip(
        STAGE_STATES,
        (Snapshot, ExtractOutput, EvidenceBundle, ClassifyStageOutput, VerifyStageOutput,
         PlanOutput, ActOutput, ActOutput),
        strict=True,
    )
)  # fmt: skip
END_EVENTS = {state: f"run.{state.lower()}" for state in TERMINAL_STATES}
EXISTING_REPAIR_PR = "EXISTING_REPAIR_PR"
NEWER_HEAD = (
    "SELECT 1 FROM jobs WHERE repo = ? AND pr_number = ? AND job_key != ? AND created_at > ?"
    " AND state NOT IN ('FAILED', 'HALTED', 'SKIPPED', 'SUPERSEDED') LIMIT 1"
)
# Any kill since the run started halts it, also after a release (T19, KSD K5).
KILLED_SINCE_START = (
    "SELECT 1 FROM audit_events WHERE type = 'control.kill_engaged' AND seq >"
    " (SELECT MIN(seq) FROM audit_events WHERE run_id = ? AND type = 'run.stage_started')"
    " LIMIT 1"
)
# API 3.1 step 7: reconciled before anything is executed again.
UNRESOLVED_ACTIONS = (
    "SELECT idempotency_key FROM actions WHERE job_id = ?"
    " AND (status IN ('attempted', 'cancel_requested', 'cancel_outcome_unknown')"
    " OR (sent = 1 AND status NOT IN ('executed', 'executed_before_cancel')))"
    " ORDER BY attempted_at, rowid"
)

logger = logging.getLogger(__name__)


def _event(job: Job, stage: str, reason: str | None = None) -> dict:
    """`run.*` payload (AGENT_STATE_MACHINE section 8)."""
    payload = {
        "run_id": job.job_id,
        "stage": str(stage),
        "attempt": job.attempt,
        "attempt_no": job.attempt_no,
    }
    return payload | ({"reason_code": reason} if reason else {})


def _status_proposal(job: Job, context: str, state: str, description: str) -> ActionProposal:
    """A status the worker writes itself, keyed as a mutable action (LLD section 8)."""
    sha = job.trigger.head_sha
    content = idempotency_key(state, description)[:CONTENT_KEY_CHARS]
    key = idempotency_key(
        job.job_key,
        f"a{job.attempt_no}",
        ActionType.SET_STATUS,
        f"{sha}:{context}",
        content,
    )
    params = {"sha": sha, "context": context, "state": state, "description": description}
    return ActionProposal(action_type=ActionType.SET_STATUS, idempotency_key=key, params=params)


def _stand_in(name: str, outputs: dict, model_was_needed: bool) -> BaseModel:
    if name == RunState.EVIDENCE:
        return EvidenceBundle(
            evidence=(), evaluated_entry_ids=(), capped_count=0, deterministic_flags={}
        )
    if name == RunState.CLASSIFYING:
        # Needed but never run means guard 4 skipped it (T7); otherwise nothing changed (T6).
        reason = "BUDGET_EXCEEDED" if model_was_needed else None
        return ClassifyStageOutput(verdicts=(), usage=(), degraded_reason=reason)
    if name == RunState.VERIFYING:
        return VerifyStageOutput(results=(), usage=(), failed=False)
    if name == RunState.PLANNING:
        guard = outputs[RunState.EXTRACTING].guard_findings
        return PlanOutput(
            final_verdicts=(), validations=(), proposals=(), new_file_contents={},
            verified_repairs=(), effective_guard_findings=guard,
        )  # fmt: skip
    return ActOutput(outcomes=())


def _fill_skipped(outputs: dict, state: str) -> None:
    """Stand-ins for stages a transition jumped over, so later stages can read every input."""
    bundle = outputs.get(RunState.EVIDENCE)
    needed = bundle is not None and classify.needs_model(bundle)
    for name in STAGE_STATES[: STAGE_STATES.index(state)]:
        if name not in outputs:
            outputs[name] = _stand_in(name, outputs, needed)


def _linked_repair_pr(acted: ActOutput) -> str | None:
    """The open repair PR that ACTING skipped for, also after a restart."""
    return next((o.forge_ref for o in acted.outcomes if o.detail == EXISTING_REPAIR_PR), None)


class Worker:
    def __init__(
        self,
        db: Database,
        stages: Sequence[Stage],
        killswitch: KillSwitch,
        clock: Callable[[], str],
        context_for: Callable[[Job], RunContext],
        *,
        export: Callable[[str], Awaitable[object]] | None = None,
    ) -> None:
        self._jobs = JobStore(db)
        self._stages = {stage.name: stage for stage in stages}
        self._killswitch = killswitch
        self._clock = clock
        self._context_for = context_for
        self.export = export
        self._retry = RetryPolicy()
        self._stop: asyncio.Event | None = None
        self._stopping = False

    async def run_once(self) -> bool:
        """Advance one job until it ends or waits. False if nothing runnable or kill engaged."""
        if self._stopping:
            return False
        await self._halt_killed_runs()
        if await self._killswitch.engaged():
            return False
        job = await self._next_job()
        if job is None:
            return False
        await self._run_job(job, self._context_for(job))
        return True

    async def run_forever(self, stop: asyncio.Event) -> None:
        """Until `stop`: then in-flight calls are cancelled and no state changes (ASM 6)."""
        self._stop = stop
        canceller = asyncio.create_task(self._cancel_when(stop))
        try:
            while not stop.is_set() and not self._stopping:
                try:
                    worked = await self.run_once()
                except Exception:  # a database hiccup must not end the worker
                    logger.exception("worker pass failed; retrying")
                    worked = False
                if not worked:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop.wait(), IDLE_POLL_S)
        finally:
            canceller.cancel()
            await self._killswitch.audit.append("system", "system.stopped", {})

    async def recover_on_startup(self) -> int:
        """Every non-terminal job is runnable from its checkpoints; report the interrupted."""
        jobs = await self._jobs.non_terminal()
        for job in jobs:
            if job.state != RunState.QUEUED:
                payload = _event(job, job.resume_stage or job.state)
                await self._killswitch.audit.append("system", "run.recovered", payload, job.job_id)
        return len(jobs)

    async def _cancel_when(self, stop: asyncio.Event) -> None:
        await stop.wait()
        self._killswitch.inflight.cancel_all_for_shutdown()

    async def _is_killed(self, run_id: str) -> bool:
        """Engaged now, or engaged at any time since the run started."""
        if await self._killswitch.engaged():
            return True
        query = (KILLED_SINCE_START, (run_id,))
        return bool(await self._jobs.db.read(lambda c: c.execute(*query).fetchone()))

    async def _halt_killed_runs(self) -> None:
        """Halt waiting and interrupted runs: no call of theirs is in flight to cancel.
        A QUEUED run has not started and stays queued (KSD section 3)."""
        for job in await self._jobs.non_terminal():
            if job.state != RunState.QUEUED and await self._is_killed(job.job_id):
                await self._record_interrupted_actions(job)
                await self._finish(job, RunState.HALTED)

    async def _record_interrupted_actions(self, job: Job) -> None:
        """Record what really happened to unresolved actions: reads only, so it is allowed
        while engaged. A failure never keeps the run from halting."""
        ctx = self._context_for(job)
        for key in await self._unresolved_actions(job.job_id):
            try:
                await ctx.gateway.reconcile(key)
            except Exception:
                logger.exception("could not reconcile action %s of run %s", key, job.job_id)

    async def _next_job(self) -> Job | None:
        """The oldest runnable job. One found inside a stage was interrupted."""
        now = self._clock()
        return next(
            (
                job
                for job in await self._jobs.non_terminal()
                if job.state != RunState.RETRY_WAIT or job.next_attempt_at <= now
            ),
            None,
        )

    async def _run_job(self, job: Job, ctx: RunContext) -> None:
        try:
            current = await self._enter(job, ctx)
            while current and not (self._stop and self._stop.is_set()):
                current = await self._step(current, ctx)
        except ShutdownCancelled:  # before ActionCancelled: the job stays in its stage
            self._stopping = True
        except (ActionCancelled, KillSwitchEngaged):
            await self._halt(ctx)
        except Exception as err:  # noqa: BLE001 - one bad run must not stop the worker
            await self._on_error(ctx, err)

    async def _enter(self, job: Job, ctx: RunContext) -> Job | None:
        """Load the checkpoints and bring the job into the stage it has to run."""
        for name, model in OUTPUT_MODELS.items():
            if output := await self._jobs.stage_output(job.job_id, name, model):
                ctx.outputs[name] = output
        if await self._blocked(job, ctx):
            return None
        if job.state == RunState.QUEUED:
            return await self._move(job, RunState.SNAPSHOTTING)
        if job.state == RunState.RETRY_WAIT:
            return await self._move(job, job.resume_stage)
        return job

    async def _step(self, job: Job, ctx: RunContext) -> Job | None:
        """Run the job's stage and take one transition; None once the run has ended."""
        output = await self._execute(job, ctx)
        ctx.outputs[job.state] = output
        target = await self._route(job, ctx)
        if await self._blocked(job, ctx, output=output, target=target):
            return None
        if target == RunState.SKIPPED:
            description = "no instruction files"
            proposal = _status_proposal(job, STATUS_CONTEXTS[0], "success", description)
            await ctx.gateway.execute(job.job_id, proposal)
        if target in TERMINAL_STATES:
            await self._finish(job, target, output=output)
            return None
        return await self._move(job, target, output)

    async def _blocked(
        self,
        job: Job,
        ctx: RunContext,
        *,
        output: BaseModel | None = None,
        target: str | None = None,
    ) -> bool:
        """The boundary guards of ASM section 3, in order. True if the run ended here."""
        if await self._is_killed(job.job_id):
            await self._finish(job, RunState.HALTED, output=output)
        elif (job.resume_stage or job.state) not in WRITE_STAGES and await self._superseded(
            job, ctx, target
        ):
            await self._finish(job, RunState.SUPERSEDED, output=output)
        elif self._timed_out(job):
            await self._fail(job, ctx, "RUN_TIMEOUT", output)
        else:
            return False
        return True

    async def _superseded(self, job: Job, ctx: RunContext, target: str | None) -> bool:
        values = (job.repo, job.pr_number, job.job_key, job.created_at)
        if await self._jobs.db.read(lambda c: c.execute(NEWER_HEAD, values).fetchone()):
            return True
        if target != RunState.ACTING:
            return False
        head = await ctx.forge.get_pr_head_sha(job.trigger.repo, job.pr_number)
        return head != job.trigger.head_sha

    def _timed_out(self, job: Job) -> bool:
        if job.started_at is None:  # time spent QUEUED does not count
            return False
        age = datetime.fromisoformat(self._clock()) - datetime.fromisoformat(job.started_at)
        return age.total_seconds() > RUN_TIMEOUT_S

    async def _execute(self, job: Job, ctx: RunContext) -> BaseModel:
        state = job.state
        _fill_skipped(ctx.outputs, state)
        if state in WRITE_STAGES:
            await self._reconcile(ctx)
        if state == RunState.ACTING and (skipped := await self._skip_for_open_pr(ctx)):
            return skipped
        if state == RunState.REPORTING:
            ctx.existing_repair_pr = _linked_repair_pr(ctx.output(RunState.ACTING, ActOutput))
        try:
            return await self._run_stage(self._stages[state], ctx)
        except Exception as err:
            if state not in MODEL_STAGES or not self._degrades(err, job.attempt + 1):
                raise
            return await self._degraded(job, ctx, err)
        finally:
            if state in MODEL_STAGES:
                await self._sync_cost(ctx)

    async def _run_stage(self, stage: Stage, ctx: RunContext) -> BaseModel:
        limit = STAGE_TIMEOUT_S.get(stage.name)
        if limit is None:
            return await stage.run(ctx)
        try:
            async with asyncio.timeout(limit):
                return await stage.run(ctx)
        except TimeoutError as err:
            if stage.name not in FORGE_READ_STAGES:
                # Pure stage: no retry, because its abandoned thread is still running.
                raise
            raise ForgeRetryableError(f"{stage.name} exceeded {limit} s") from err

    def _degrades(self, err: Exception, attempt: int) -> bool:
        """A model failure that ends in verdicts without a model (ASM 4.2 and 4.3)."""
        decision = self._retry.classify(err)
        if decision == "retry" and isinstance(err, ModelError):
            return self._retry.delay(attempt, getattr(err, "retry_after_s", None)) is None
        return decision == "degrade"

    async def _degraded(self, job: Job, ctx: RunContext, err: Exception) -> BaseModel:
        reason = degraded_reason(err)
        await self._audit_degraded(job, ctx, reason)
        if job.state == RunState.CLASSIFYING:
            return ClassifyStageOutput(verdicts=(), usage=(), degraded_reason=reason)
        return VerifyStageOutput(results=(), usage=(), failed=True)

    async def _unresolved_actions(self, run_id: str) -> list[str]:
        query = (UNRESOLVED_ACTIONS, (run_id,))
        rows = await self._jobs.db.read(lambda c: c.execute(*query).fetchall())
        return [row["idempotency_key"] for row in rows]

    async def _reconcile(self, ctx: RunContext) -> None:
        for key in await self._unresolved_actions(ctx.run_id):
            await ctx.gateway.reconcile(key)

    async def _skip_for_open_pr(self, ctx: RunContext) -> ActOutput | None:
        """One open repair PR per source PR (LLD section 8)."""
        proposals = ctx.output(RunState.PLANNING, PlanOutput).proposals
        prefix = f"contextproof/repair/pr-{ctx.trigger.pr_number}-"
        urls = await ctx.forge.find_open_prs_by_head_prefix(ctx.trigger.repo, prefix)
        if not urls or not proposals:
            return None
        ctx.existing_repair_pr = urls[0]
        outcomes = tuple(
            ActionOutcome(
                idempotency_key=proposal.idempotency_key,
                action_type=proposal.action_type,
                status="skipped_duplicate",
                detail=EXISTING_REPAIR_PR,
                forge_ref=urls[0],
            )
            for proposal in proposals
        )
        for outcome in outcomes:
            payload = outcome.model_dump(mode="json")
            await ctx.audit.append("system", "action.outcome", payload, ctx.run_id)
        return ActOutput(outcomes=outcomes)

    async def _route(self, job: Job, ctx: RunContext) -> RunState:
        """The next state for a finished stage (ASM section 1.2, T2 to T15)."""
        state = job.state
        match state:
            case RunState.SNAPSHOTTING:
                return RunState.EXTRACTING
            case RunState.EXTRACTING:
                return await self._after_extracting(job, ctx)
            case RunState.EVIDENCE:
                return await self._after_evidence(job, ctx)
            case RunState.CLASSIFYING:
                verdicts = ctx.output(state, ClassifyStageOutput).verdicts
                flagged = any(v.label in FLAGGED_LABELS for v in verdicts)
                return RunState.VERIFYING if flagged else RunState.PLANNING
            case RunState.VERIFYING:
                return RunState.PLANNING
            case RunState.PLANNING:
                proposals = ctx.output(state, PlanOutput).proposals
                return RunState.ACTING if proposals else RunState.REPORTING
            case RunState.ACTING:
                return RunState.REPORTING
            case _:
                return RunState.DONE

    async def _after_extracting(self, job: Job, ctx: RunContext) -> RunState:
        snapshot = ctx.output(RunState.SNAPSHOTTING, Snapshot)
        incomplete = ctx.output(RunState.EXTRACTING, ExtractOutput).incomplete_files
        paths = {*snapshot.instruction_files_base, *snapshot.instruction_files_head}
        paths |= {*snapshot.oversized_files}
        if not paths and not incomplete:
            return RunState.SKIPPED
        if snapshot.changeset_too_large:
            reason = "CHANGESET_TOO_LARGE"
        elif paths <= {*incomplete, *snapshot.oversized_files}:
            reason = "INPUT_TOO_LARGE"
        else:
            return RunState.EVIDENCE
        await self._audit_degraded(job, ctx, reason)
        return RunState.REPORTING

    async def _after_evidence(self, job: Job, ctx: RunContext) -> RunState:
        if not classify.needs_model(ctx.output(RunState.EVIDENCE, EvidenceBundle)):
            return RunState.PLANNING
        if await self._budget_exhausted(ctx):
            await self._audit_degraded(job, ctx, "BUDGET_EXCEEDED")
            return RunState.PLANNING
        return RunState.CLASSIFYING

    async def _audit_degraded(self, job: Job, ctx: RunContext, reason: str) -> None:
        payload = _event(job, job.state, reason)
        await ctx.audit.append("system", "run.degraded", payload, job.job_id)

    async def _spend(self, query: str, parameters: tuple) -> float:
        return await self._jobs.db.read(lambda c: c.execute(query, parameters).fetchone()[0])

    async def _budget_exhausted(self, ctx: RunContext) -> bool:
        """Guard 4: nothing left of the run or the UTC-day budget."""
        today = self._jobs.db.now()[:DATE_CHARS]
        run_spent = await self._spend(RUN_SPEND, (ctx.run_id,))
        day_spent = await self._spend(DAY_SPEND, (DATE_CHARS, today))
        settings = ctx.settings
        return run_spent >= settings.max_run_cost_usd or day_spent >= settings.max_daily_cost_usd

    async def _sync_cost(self, ctx: RunContext) -> None:
        """Mirror the ledger onto the job, which reports and the dashboard read."""
        spent = await self._spend(RUN_SPEND, (ctx.run_id,))
        if spent != ctx.cost_usd:
            await self._jobs.add_cost(ctx.run_id, spent - ctx.cost_usd)
            ctx.cost_usd = spent

    async def _move(self, job: Job, target: str, output: BaseModel | None = None) -> Job:
        """Checkpoint, state change and audit rows commit together."""
        audit = self._killswitch.audit

        def record(conn) -> None:
            if output is not None:
                done = _event(job, job.state)
                audit.append_in(conn, "system", "run.stage_completed", done, job.job_id)
            started = _event(job, target)
            audit.append_in(conn, "system", "run.stage_started", started, job.job_id)

        stage = job.state if output is not None else None
        await self._jobs.transition(job.job_id, target, stage=stage, output=output, hook=record)
        return await self._jobs.get(job.job_id)

    async def _finish(
        self,
        job: Job,
        target: RunState,
        *,
        output: BaseModel | None = None,
        reason: str | None = None,
    ) -> None:
        def record(conn) -> None:
            payload = _event(job, job.resume_stage or job.state, reason)
            self._killswitch.audit.append_in(
                conn, "system", END_EVENTS[target], payload, job.job_id
            )

        await self._jobs.transition(
            job.job_id, target, stage=job.state if output is not None else None,
            output=output, reason_code=reason, hook=record,
        )  # fmt: skip
        if self.export:
            try:
                await self.export(job.job_id)
            except Exception:  # the run is over; a missing trace file can be exported again
                logger.exception("trace export of run %s failed", job.job_id)

    async def _halt(self, ctx: RunContext) -> None:
        job = await self._jobs.get(ctx.run_id)
        if job.state not in TERMINAL_STATES:
            await self._finish(job, RunState.HALTED)

    async def _fail(
        self, job: Job, ctx: RunContext, reason: str, output: BaseModel | None = None
    ) -> None:
        await self._finish(job, RunState.FAILED, output=output, reason=reason)
        for context in STATUS_CONTEXTS:  # best effort (ASM 4.5)
            proposal = _status_proposal(job, context, "error", f"run failed: {reason}")
            try:
                await ctx.gateway.execute(job.job_id, proposal)
            except Exception:
                logger.exception("could not set %s on failed run %s", context, job.job_id)

    async def _on_error(self, ctx: RunContext, err: Exception) -> None:
        job = await self._jobs.get(ctx.run_id)
        if job.state in TERMINAL_STATES:
            logger.error("run %s failed after it ended", job.job_id, exc_info=err)
        elif await self._is_killed(job.job_id):
            await self._finish(job, RunState.HALTED)
        elif (delay := self._retry_delay(job, err)) is not None:
            await self._schedule_retry(job, delay)
        else:
            logger.error("run %s failed in %s", job.job_id, job.state, exc_info=err)
            await self._fail(job, ctx, failure_reason(err))

    def _retry_delay(self, job: Job, err: Exception) -> float | None:
        if job.state not in STAGE_STATES or self._retry.classify(err) != "retry":
            return None
        return self._retry.delay(job.attempt + 1, getattr(err, "retry_after_s", None))

    async def _schedule_retry(self, job: Job, delay: float) -> None:
        due = datetime.fromisoformat(self._clock()) + timedelta(seconds=math.ceil(delay))

        def record(conn) -> None:
            payload = _event(job, job.state)
            self._killswitch.audit.append_in(
                conn, "system", "run.retry_scheduled", payload, job.job_id
            )

        at = due.strftime("%Y-%m-%dT%H:%M:%SZ")
        await self._jobs.schedule_retry(job.job_id, job.state, at, hook=record)
