"""Jobs, attempts and checkpoints (AGENT_STATE_MACHINE sections 1 and 6)."""

import hashlib
import secrets
import sqlite3
import time
from typing import TypeVar

from pydantic import BaseModel

from contextproof_agent.config import DEFAULT_MAX_ATTEMPTS_PER_JOB_KEY
from contextproof_agent.domain.errors import InvalidTransition
from contextproof_agent.domain.models import FrozenModel, Trigger
from contextproof_agent.runtime.state_machine import (
    PRE_ACTING_STAGES,
    TERMINAL_STATES,
    RunState,
    check_transition,
)
from contextproof_agent.store.db import Database, Hook

OutputT = TypeVar("OutputT", bound=BaseModel)
JOB_KEY_CHARS = 16
IDEMPOTENCY_KEY_CHARS = 24
RERUNNABLE = (RunState.FAILED, RunState.HALTED)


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


def _job(row: sqlite3.Row) -> Job:
    fields = dict(row)
    fields["trigger"] = Trigger.model_validate_json(fields.pop("trigger_json"))
    return Job(**fields)


def _find(conn: sqlite3.Connection, job_id: str) -> Job | None:
    row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    return _job(row) if row else None


def _require(conn: sqlite3.Connection, job_id: str, to_state: str) -> Job:
    if job := _find(conn, job_id):
        return job
    raise InvalidTransition(None, to_state, f"unknown job {job_id}")


def _latest_attempt(conn: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    query = (
        "SELECT job_id, state, attempt_no FROM jobs WHERE job_key = ?"
        " ORDER BY attempt_no DESC LIMIT 1"
    )
    return conn.execute(query, (key,)).fetchone()


def _insert_attempt(
    conn: sqlite3.Connection, trigger: Trigger, now: str, max_attempts: int
) -> tuple[str, bool]:
    """A new job unless the latest attempt is live, finished, or the limit is reached."""
    key = trigger_job_key(trigger)
    latest = _latest_attempt(conn, key)
    if latest and (latest["state"] not in RERUNNABLE or latest["attempt_no"] >= max_attempts):
        return latest["job_id"], False
    job_id = new_job_id()
    conn.execute(
        "INSERT INTO jobs (job_id, job_key, attempt_no, repo, pr_number, trigger_json,"
        " state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (job_id, key, latest["attempt_no"] + 1 if latest else 1, trigger.repo.full_name,
         trigger.pr_number, trigger.model_dump_json(), RunState.QUEUED, now, now),
    )  # fmt: skip
    return job_id, True


def _check_rerun(conn: sqlite3.Connection, job: Job, max_attempts: int) -> None:
    """Only the latest attempt of a job key can be rerun, within the attempt limit."""
    latest = _latest_attempt(conn, job.job_key)
    if latest["job_id"] != job.job_id:
        detail = f"not the latest attempt; latest is {latest['job_id']}"
    elif job.state not in RERUNNABLE:
        detail = "only FAILED or HALTED"
    elif job.attempt_no >= max_attempts:
        detail = f"attempt limit {max_attempts} reached"
    else:
        return
    raise InvalidTransition(job.state, RunState.QUEUED, detail)


def _check_resume(job: Job, to_state: str) -> None:
    """Rules the pair table cannot express: RETRY_WAIT carries a resume stage."""
    if to_state == RunState.RETRY_WAIT:
        raise InvalidTransition(job.state, to_state, "use schedule_retry")
    if job.state != RunState.RETRY_WAIT:
        return
    if to_state == RunState.SUPERSEDED and job.resume_stage not in PRE_ACTING_STAGES:
        raise InvalidTransition(job.state, to_state, f"resuming {job.resume_stage}")
    if to_state not in TERMINAL_STATES and to_state != job.resume_stage:
        raise InvalidTransition(job.state, to_state, f"must resume {job.resume_stage}")


def _checkpoint(
    conn: sqlite3.Connection, job: Job, stage: str, output: BaseModel, finished: tuple[str, str]
) -> None:
    to_state, now = finished
    status = "failed" if to_state == RunState.FAILED else "completed"
    conn.execute(
        "INSERT OR REPLACE INTO stage_results VALUES (?, ?, ?, ?, ?, ?, ?)",
        (job.job_id, stage, status, output.model_dump_json(), job.updated_at, now, job.attempt),
    )


def _move(conn: sqlite3.Connection, job: Job, to_state: str, reason: str | None, now: str) -> None:
    is_resume = job.state == RunState.RETRY_WAIT
    starts_run = job.state == RunState.QUEUED and to_state == RunState.SNAPSHOTTING
    conn.execute(
        "UPDATE jobs SET state = ?, reason_code = ?, updated_at = ?, started_at = ?,"
        " attempt = ?, resume_stage = NULL, next_attempt_at = NULL WHERE job_id = ?",
        (to_state, reason, now, now if starts_run else job.started_at,
         job.attempt if is_resume else 0, job.job_id),
    )  # fmt: skip


class JobStore:
    def __init__(self, db: Database, max_attempts: int = DEFAULT_MAX_ATTEMPTS_PER_JOB_KEY) -> None:
        self.db = db
        self.max_attempts = max_attempts

    async def get(self, job_id: str) -> Job | None:
        return await self.db.read(lambda conn: _find(conn, job_id))

    async def create_or_get(self, trigger: Trigger) -> tuple[str, bool]:
        """`(id, False)` with a FAILED or HALTED job means the attempt limit absorbed it."""
        return await self.db.write(
            lambda conn: _insert_attempt(conn, trigger, self.db.now(), self.max_attempts)
        )

    async def create_next_attempt(self, run_id: str) -> str:
        def op(conn: sqlite3.Connection) -> str:
            job = _require(conn, run_id, RunState.QUEUED)
            _check_rerun(conn, job, self.max_attempts)
            return _insert_attempt(conn, job.trigger, self.db.now(), self.max_attempts)[0]

        return await self.db.write(op)

    async def next_runnable(self, now: str) -> Job | None:
        return await self._first(
            "SELECT * FROM jobs WHERE state = 'QUEUED'"
            " OR (state = 'RETRY_WAIT' AND next_attempt_at <= ?)"
            " ORDER BY created_at, job_id LIMIT 1",
            (now,),
        )

    async def latest_for_pr(self, repo: str, pr_number: int) -> Job | None:
        return await self._first(
            "SELECT * FROM jobs WHERE repo = ? AND pr_number = ?"
            " ORDER BY created_at DESC, job_id DESC LIMIT 1",
            (repo, pr_number),
        )

    async def non_terminal(self) -> list[Job]:
        marks = ", ".join("?" * len(TERMINAL_STATES))
        query = f"SELECT * FROM jobs WHERE state NOT IN ({marks}) ORDER BY created_at, job_id"
        rows = await self.db.read(lambda c: c.execute(query, TERMINAL_STATES).fetchall())
        return [_job(row) for row in rows]

    async def transition(
        self,
        job_id: str,
        to_state: str,
        *,
        stage: str | None = None,
        output: BaseModel | None = None,
        reason_code: str | None = None,
        hook: Hook | None = None,
    ) -> None:
        """State change, checkpoint and `hook` (audit rows) commit together or not at all."""

        def op(conn: sqlite3.Connection) -> None:
            job = _require(conn, job_id, to_state)
            check_transition(job.state, to_state)
            _check_resume(job, to_state)
            now = self.db.now()
            if output is not None:
                _checkpoint(conn, job, stage or job.state, output, (to_state, now))
            _move(conn, job, to_state, reason_code, now)
            if hook:
                hook(conn)

        await self.db.write(op)

    async def schedule_retry(
        self, job_id: str, stage: str, at: str, *, hook: Hook | None = None
    ) -> None:
        def op(conn: sqlite3.Connection) -> None:
            job = _require(conn, job_id, RunState.RETRY_WAIT)
            check_transition(job.state, RunState.RETRY_WAIT)
            if stage != job.state:
                raise InvalidTransition(job.state, RunState.RETRY_WAIT, f"stage is not {stage}")
            conn.execute(
                "UPDATE jobs SET state = 'RETRY_WAIT', resume_stage = ?, next_attempt_at = ?,"
                " attempt = attempt + 1, updated_at = ? WHERE job_id = ?",
                (stage, at, self.db.now(), job_id),
            )
            if hook:
                hook(conn)

        await self.db.write(op)

    async def stage_output(self, job_id: str, stage: str, model: type[OutputT]) -> OutputT | None:
        query = (
            "SELECT output_json FROM stage_results"
            " WHERE job_id = ? AND stage = ? AND status = 'completed'"
        )
        row = await self.db.read(lambda c: c.execute(query, (job_id, stage)).fetchone())
        return model.model_validate_json(row["output_json"]) if row else None

    async def add_cost(self, job_id: str, usd: float) -> None:
        def op(conn: sqlite3.Connection) -> None:
            query = "UPDATE jobs SET cost_usd = cost_usd + ? WHERE job_id = ?"
            if conn.execute(query, (usd, job_id)).rowcount == 0:
                raise InvalidTransition(None, "cost", f"unknown job {job_id}")

        await self.db.write(op)

    async def _first(self, query: str, params: tuple) -> Job | None:
        row = await self.db.read(lambda c: c.execute(query, params).fetchone())
        return _job(row) if row else None
