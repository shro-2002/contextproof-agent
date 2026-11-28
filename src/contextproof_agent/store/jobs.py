"""Jobs. WP-01 in-memory stub; owner WP-02."""

import hashlib
import secrets
import time
from collections.abc import Callable

from pydantic import BaseModel

from contextproof_agent.domain.models import FrozenModel, Trigger
from contextproof_agent.runtime.state_machine import TERMINAL_STATES, RunState, check_transition
from contextproof_agent.store.db import Database

JOB_KEY_CHARS = 16
IDEMPOTENCY_KEY_CHARS = 24


class Job(FrozenModel):
    job_id: str
    job_key: str
    attempt_no: int
    repo: str
    pr_number: int
    trigger: Trigger
    state: str
    resume_stage: str | None
    attempt: int
    next_attempt_at: str | None
    reason_code: str | None
    cost_usd: float
    created_at: str
    started_at: str | None
    updated_at: str


def job_key(repo: str, pr_number: int, head_sha: str) -> str:
    """LLD section 8; the same for every attempt."""
    source = f"{repo}|pull_request|{pr_number}|{head_sha}"
    return hashlib.sha256(source.encode()).hexdigest()[:JOB_KEY_CHARS]


def trigger_job_key(trigger: Trigger) -> str:
    return job_key(trigger.repo.full_name, trigger.pr_number, trigger.head_sha)


def new_job_id() -> str:
    return f"run_{int(time.time() * 1000):013d}_{secrets.token_hex(4)}"


def idempotency_key(*parts: str) -> str:
    """LLD section 8: hash of the `|`-joined parts chosen by the caller."""
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:IDEMPOTENCY_KEY_CHARS]


class JobStore:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._jobs: dict[str, Job] = db.memory.setdefault("jobs", {})

    async def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    async def create_or_get(self, trigger: Trigger) -> tuple[str, bool]:
        key = trigger_job_key(trigger)
        for job in self._jobs.values():
            if job.job_key == key:
                return job.job_id, False
        now = self.db.now()
        job = Job(
            job_id=new_job_id(), job_key=key, attempt_no=1, repo=trigger.repo.full_name,
            pr_number=trigger.pr_number, trigger=trigger, state=RunState.QUEUED,
            resume_stage=None, attempt=0, next_attempt_at=None, reason_code=None,
            cost_usd=0.0, created_at=now, started_at=None, updated_at=now,
        )  # fmt: skip
        self._jobs[job.job_id] = job
        return job.job_id, True

    async def next_runnable(self, now: str) -> Job | None:
        queued = (job for job in self._jobs.values() if job.state == RunState.QUEUED)
        return next(queued, None)

    async def non_terminal(self) -> list[Job]:
        return [job for job in self._jobs.values() if job.state not in TERMINAL_STATES]

    async def transition(
        self,
        job_id: str,
        to_state: str,
        *,
        stage: str | None = None,
        output: BaseModel | None = None,
        reason_code: str | None = None,
        hook: Callable | None = None,
    ) -> None:
        job = self._jobs[job_id]
        check_transition(job.state, to_state)
        if hook:
            hook(None)
        update = {"state": to_state, "reason_code": reason_code, "updated_at": self.db.now()}
        self._jobs[job_id] = job.model_copy(update=update)
