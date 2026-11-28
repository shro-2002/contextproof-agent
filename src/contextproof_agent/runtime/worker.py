"""Worker. WP-01 stub: linear happy path, no retries, guards or recovery; owner WP-11."""

import asyncio
import contextlib
import logging
from collections.abc import Callable, Sequence

from contextproof_agent.control.killswitch import KillSwitch
from contextproof_agent.runtime.stages import RunContext, Stage
from contextproof_agent.runtime.state_machine import RunState
from contextproof_agent.store.db import Database
from contextproof_agent.store.jobs import Job, JobStore

IDLE_POLL_S = 0.25

logger = logging.getLogger(__name__)


class Worker:
    def __init__(
        self,
        db: Database,
        stages: Sequence[Stage],
        killswitch: KillSwitch,
        clock: Callable[[], str],
        context_for: Callable[[Job], RunContext],
    ) -> None:
        self._jobs = JobStore(db)
        self._stages = tuple(stages)
        self._killswitch = killswitch
        self._clock = clock
        self._context_for = context_for

    async def run_once(self) -> bool:
        """Run one job to a terminal state. False if nothing runnable or the switch is engaged."""
        if await self._killswitch.engaged():
            return False
        job = await self._jobs.next_runnable(self._clock())
        if job is None:
            return False
        ctx = self._context_for(job)
        try:
            await self._run_stages(ctx)
        except Exception as err:  # one bad run must not stop the worker
            logger.exception("run %s failed", job.job_id)
            await self._jobs.transition(job.job_id, RunState.FAILED, reason_code="UNEXPECTED_ERROR")
            payload = {"run_id": job.job_id, "error": type(err).__name__}
            await ctx.audit.append("system", "run.failed", payload, job.job_id)
        return True

    async def run_forever(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            if not await self.run_once():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), IDLE_POLL_S)

    async def recover_on_startup(self) -> int:
        return 0

    async def _run_stages(self, ctx: RunContext) -> None:
        done: str | None = None
        for stage in self._stages:
            await self._advance(ctx, stage.name, done)
            ctx.outputs[stage.name] = await stage.run(ctx)
            done = stage.name
        await self._advance(ctx, RunState.DONE, done)

    async def _advance(self, ctx: RunContext, to_state: str, done: str | None) -> None:
        """Move to the next state, checkpointing the stage that just finished."""
        output = ctx.outputs.get(done) if done else None
        await self._jobs.transition(ctx.run_id, to_state, stage=done, output=output)
        event = "run.done" if to_state == RunState.DONE else "run.stage_started"
        payload = {"run_id": ctx.run_id, "stage": str(to_state), "attempt_no": ctx.attempt_no}
        await ctx.audit.append("system", event, payload, ctx.run_id)
