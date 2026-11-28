import asyncio
import re
import sqlite3

import pytest

from contextproof_agent.domain.errors import InvalidTransition
from contextproof_agent.domain.models import ActOutput
from contextproof_agent.store.jobs import JobStore, job_key
from tests.helpers.builders import make_trigger
from tests.helpers.store import append_linked, drive

TO_PLANNING = ("SNAPSHOTTING", "EXTRACTING", "EVIDENCE", "PLANNING")


@pytest.fixture
def jobs(db):
    return JobStore(db)


async def finished_job(jobs, state):
    job_id, _ = await jobs.create_or_get(make_trigger())
    if state == "DONE":
        await drive(jobs, job_id, *TO_PLANNING, "REPORTING", "DONE")
    elif state == "SKIPPED":
        await drive(jobs, job_id, "SNAPSHOTTING", "EXTRACTING", "SKIPPED")
    else:
        await drive(jobs, job_id, state)
    return job_id


async def test_new_job_fields(jobs, clock):
    job_id, created = await jobs.create_or_get(make_trigger())
    job = await jobs.get(job_id)

    assert created
    assert re.fullmatch(r"run_\d{13}_[0-9a-f]{8}", job_id)
    assert job.job_key == job_key("local/demo-repo", 7, "b" * 40)
    assert (job.state, job.attempt_no, job.attempt, job.started_at) == ("QUEUED", 1, 0, None)
    assert job.trigger == make_trigger()
    assert job.created_at == clock()


async def test_unknown_job_is_none(jobs):
    assert await jobs.get("run_missing") is None


@pytest.mark.parametrize("state", ["FAILED", "HALTED"])
async def test_redelivery_after_failed_creates_attempt_2(jobs, state):
    first = await finished_job(jobs, state)
    second, created = await jobs.create_or_get(make_trigger(delivery_id="local-2"))
    job = await jobs.get(second)

    assert created and second != first
    assert (job.attempt_no, job.job_key) == (2, (await jobs.get(first)).job_key)


@pytest.mark.parametrize("state", ["DONE", "SKIPPED", "SUPERSEDED", "SNAPSHOTTING", "QUEUED"])
async def test_redelivery_after_done_absorbed(jobs, state):
    if state == "QUEUED":
        first, _ = await jobs.create_or_get(make_trigger())
    else:
        first = await finished_job(jobs, state)
    assert await jobs.create_or_get(make_trigger(delivery_id="local-2")) == (first, False)


async def test_concurrent_deliveries_create_one_job(jobs):
    results = await asyncio.gather(*(jobs.create_or_get(make_trigger()) for _ in range(50)))
    assert len({job_id for job_id, _ in results}) == 1
    assert sum(created for _, created in results) == 1


async def test_create_next_attempt_for_halted(jobs):
    first = await finished_job(jobs, "HALTED")
    second = await jobs.create_next_attempt(first)
    job = await jobs.get(second)

    assert (job.state, job.attempt_no) == ("QUEUED", 2)
    assert job.job_key == (await jobs.get(first)).job_key
    with pytest.raises(InvalidTransition, match=second):
        await jobs.create_next_attempt(first)


async def test_rerun_rejects_done_run(jobs):
    done = await finished_job(jobs, "DONE")
    with pytest.raises(InvalidTransition):
        await jobs.create_next_attempt(done)
    with pytest.raises(InvalidTransition):
        await jobs.create_next_attempt("run_missing")


async def test_terminal_state_never_reentered(jobs):
    done = await finished_job(jobs, "DONE")
    with pytest.raises(InvalidTransition):
        await jobs.transition(done, "FAILED")


async def test_transition_writes_checkpoint(jobs):
    job_id, _ = await jobs.create_or_get(make_trigger())
    await drive(jobs, job_id, *TO_PLANNING, "ACTING")
    output = ActOutput(outcomes=())
    await jobs.transition(job_id, "REPORTING", stage="ACTING", output=output)

    assert await jobs.stage_output(job_id, "ACTING", ActOutput) == output
    assert await jobs.stage_output(job_id, "REPORTING", ActOutput) is None


async def test_failed_checkpoint_is_not_returned(jobs):
    job_id, _ = await jobs.create_or_get(make_trigger())
    await drive(jobs, job_id, "SNAPSHOTTING")
    await jobs.transition(job_id, "FAILED", output=ActOutput(outcomes=()), reason_code="X")

    assert await jobs.stage_output(job_id, "SNAPSHOTTING", ActOutput) is None
    assert (await jobs.get(job_id)).reason_code == "X"


async def test_transition_atomic_with_hook_failure(jobs, db):
    job_id, _ = await jobs.create_or_get(make_trigger())
    await drive(jobs, job_id, "SNAPSHOTTING")

    def hook(conn):
        append_linked(conn, {})
        raise RuntimeError("audit write failed")

    with pytest.raises(RuntimeError):
        await jobs.transition(job_id, "EXTRACTING", output=ActOutput(outcomes=()), hook=hook)

    counts = await db.read(
        lambda c: [
            c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("stage_results", "audit_events")
        ]
    )
    assert (await jobs.get(job_id)).state == "SNAPSHOTTING"
    assert counts == [0, 0]


async def test_invalid_transition_changes_nothing(jobs):
    job_id, _ = await jobs.create_or_get(make_trigger())
    with pytest.raises(InvalidTransition):
        await jobs.transition(job_id, "DONE")
    with pytest.raises(InvalidTransition):
        await jobs.transition("run_missing", "FAILED")
    assert (await jobs.get(job_id)).state == "QUEUED"


async def test_started_at_set_on_first_pick(jobs, clock):
    job_id, _ = await jobs.create_or_get(make_trigger())
    clock.advance(20 * 60)
    picked_at = clock()
    await drive(jobs, job_id, "SNAPSHOTTING")
    clock.advance(5)
    await jobs.schedule_retry(job_id, "SNAPSHOTTING", clock())
    await drive(jobs, job_id, "SNAPSHOTTING")

    job = await jobs.get(job_id)
    assert job.started_at == picked_at != job.created_at


async def test_retry_persists_stage_attempt_and_time(jobs, clock):
    job_id, _ = await jobs.create_or_get(make_trigger())
    await drive(jobs, job_id, "SNAPSHOTTING")
    await jobs.schedule_retry(job_id, "SNAPSHOTTING", "2026-11-28T09:00:30Z")
    waiting = await jobs.get(job_id)

    assert (waiting.state, waiting.resume_stage, waiting.attempt) == (
        "RETRY_WAIT",
        "SNAPSHOTTING",
        1,
    )
    assert await jobs.next_runnable(clock()) is None
    assert (await jobs.next_runnable("2026-11-28T09:00:30Z")).job_id == job_id
    with pytest.raises(InvalidTransition):
        await jobs.transition(job_id, "EVIDENCE")
    await drive(jobs, job_id, "SNAPSHOTTING")
    resumed = await jobs.get(job_id)
    assert (resumed.attempt, resumed.resume_stage, resumed.next_attempt_at) == (1, None, None)
    await drive(jobs, job_id, "EXTRACTING")
    assert (await jobs.get(job_id)).attempt == 0


async def test_retry_wait_requires_schedule_retry(jobs):
    job_id, _ = await jobs.create_or_get(make_trigger())
    await drive(jobs, job_id, "SNAPSHOTTING")
    with pytest.raises(InvalidTransition):
        await jobs.transition(job_id, "RETRY_WAIT")
    with pytest.raises(InvalidTransition):
        await jobs.schedule_retry(job_id, "EVIDENCE", "2026-11-28T09:00:30Z")


@pytest.mark.parametrize(("stage", "allowed"), [("PLANNING", True), ("ACTING", False)])
async def test_retry_wait_superseded_only_before_acting(jobs, stage, allowed):
    job_id, _ = await jobs.create_or_get(make_trigger())
    await drive(jobs, job_id, *TO_PLANNING)
    if stage == "ACTING":
        await drive(jobs, job_id, "ACTING")
    await jobs.schedule_retry(job_id, stage, "2026-11-28T09:00:30Z")

    if allowed:
        await jobs.transition(job_id, "SUPERSEDED")
    else:
        with pytest.raises(InvalidTransition):
            await jobs.transition(job_id, "SUPERSEDED")


async def test_next_runnable_is_oldest_first(jobs, clock):
    first, _ = await jobs.create_or_get(make_trigger())
    clock.advance(1)
    second, _ = await jobs.create_or_get(make_trigger(pr_number=8))

    assert (await jobs.next_runnable(clock())).job_id == first
    await drive(jobs, first, "SNAPSHOTTING")
    assert (await jobs.next_runnable(clock())).job_id == second
    assert [job.job_id for job in await jobs.non_terminal()] == [first, second]


async def test_latest_for_pr_and_cost(jobs, clock):
    await jobs.create_or_get(make_trigger())
    clock.advance(1)
    newer, _ = await jobs.create_or_get(make_trigger(head_sha="e" * 40))
    await jobs.add_cost(newer, 0.01)
    await jobs.add_cost(newer, 0.02)

    latest = await jobs.latest_for_pr("local/demo-repo", 7)
    assert latest.job_id == newer
    assert latest.cost_usd == pytest.approx(0.03)
    assert await jobs.latest_for_pr("local/demo-repo", 99) is None
    with pytest.raises(InvalidTransition):
        await jobs.add_cost("run_missing", 1.0)


async def test_jobs_state_check_constraint(jobs, db):
    job_id, _ = await jobs.create_or_get(make_trigger())
    with pytest.raises(sqlite3.IntegrityError):
        await db.write(
            lambda c: c.execute("UPDATE jobs SET state = 'LOST' WHERE job_id = ?", (job_id,))
        )


async def fail(jobs, job_id):
    await jobs.transition(job_id, "FAILED")
    return job_id


async def test_rerun_only_latest_attempt(jobs):
    first = await fail(jobs, (await jobs.create_or_get(make_trigger()))[0])
    second = await fail(jobs, await jobs.create_next_attempt(first))

    with pytest.raises(InvalidTransition, match=second):
        await jobs.create_next_attempt(first)
    assert len(await jobs.non_terminal()) == 0
    assert (await jobs.get(await jobs.create_next_attempt(second))).attempt_no == 3


async def test_redelivery_attempt_limit(db):
    jobs = JobStore(db, max_attempts=2)
    first = await fail(jobs, (await jobs.create_or_get(make_trigger()))[0])
    second, created = await jobs.create_or_get(make_trigger(delivery_id="again"))
    assert created and second != first
    await fail(jobs, second)

    assert await jobs.create_or_get(make_trigger(delivery_id="third")) == (second, False)


async def test_rerun_attempt_limit(db):
    jobs = JobStore(db, max_attempts=1)
    only = await fail(jobs, (await jobs.create_or_get(make_trigger()))[0])

    with pytest.raises(InvalidTransition, match="attempt limit"):
        await jobs.create_next_attempt(only)


async def test_default_attempt_limit_is_five(jobs):
    job_id, _ = await jobs.create_or_get(make_trigger())
    for _ in range(4):
        job_id = await jobs.create_next_attempt(await fail(jobs, job_id))
    await fail(jobs, job_id)

    assert (await jobs.get(job_id)).attempt_no == 5
    assert await jobs.create_or_get(make_trigger()) == (job_id, False)


async def test_concurrent_redeliveries_cannot_pass_the_limit(db):
    jobs = JobStore(db, max_attempts=2)
    await fail(jobs, (await jobs.create_or_get(make_trigger()))[0])
    results = await asyncio.gather(*(jobs.create_or_get(make_trigger()) for _ in range(20)))

    assert sum(created for _, created in results) == 1
    assert len({job_id for job_id, _ in results}) == 1
