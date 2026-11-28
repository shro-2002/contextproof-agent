"""WP-15 repeated deliveries resolve through the job key (ASM section 1.3, ADR-024)."""

import asyncio

import pytest

from tests.helpers.ingress import audit_outcomes, deliver, edited, fixture_body, rows
from tests.helpers.store import drive

ANALYSIS = ("SNAPSHOTTING", "EXTRACTING", "EVIDENCE", "CLASSIFYING", "VERIFYING", "PLANNING")
LIVE_OR_FINISHED = {
    "queued": (),
    "running": ("SNAPSHOTTING",),
    "done": (*ANALYSIS, "ACTING", "REPORTING", "DONE"),
    "skipped": ("SNAPSHOTTING", "EXTRACTING", "SKIPPED"),
    "superseded": (*ANALYSIS, "SUPERSEDED"),
}


async def first_run(client, delivery: str = "d-1") -> str:
    response = await deliver(client, fixture_body("pr_opened"), delivery=delivery)
    return response.json()["data"]["job_id"]


async def spend_every_attempt(runtime, client) -> str:
    """Fail the first run and each redelivery of it until the attempt limit is reached."""
    job_id = await first_run(client)
    for _ in range(runtime.jobs.max_attempts - 1):
        await drive(runtime.jobs, job_id, "SNAPSHOTTING", "FAILED")
        job_id = await first_run(client)
    await drive(runtime.jobs, job_id, "SNAPSHOTTING", "FAILED")
    return job_id


def limit_events(runtime) -> list:
    return [event for event in runtime.audit.events if event.type == "run.attempt_limit"]


@pytest.mark.parametrize("states", list(LIVE_OR_FINISHED.values()), ids=list(LIVE_OR_FINISHED))
async def test_duplicate_delivery_202_duplicate(runtime, client, states):
    job_id = await first_run(client)
    await drive(runtime.jobs, job_id, *states)

    second = await deliver(client, fixture_body("pr_opened"))

    assert second.status_code == 202
    assert second.json()["data"] == {"job_id": job_id, "duplicate": True}
    assert len(await rows(runtime, "jobs")) == 1
    [row] = await rows(runtime, "deliveries")
    assert (row["outcome"], row["job_id"], row["received_count"]) == ("enqueued", job_id, 2)
    assert row["last_received_at"] is not None
    assert audit_outcomes(runtime) == ["enqueued", "duplicate"]
    assert limit_events(runtime) == []


@pytest.mark.parametrize("ending", ["FAILED", "HALTED"])
async def test_same_delivery_after_failed_creates_next_attempt(runtime, client, ending):
    first = await first_run(client)
    await drive(runtime.jobs, first, "SNAPSHOTTING", ending)

    again = await deliver(client, fixture_body("pr_opened"))

    data = again.json()["data"]
    assert (again.status_code, data["duplicate"]) == (202, False)
    before, after = await runtime.jobs.get(first), await runtime.jobs.get(data["job_id"])
    assert (after.attempt_no, after.state) == (before.attempt_no + 1, "QUEUED")
    assert after.job_key == before.job_key
    [row] = await rows(runtime, "deliveries")
    assert (row["job_id"], row["received_count"]) == (after.job_id, 2)
    assert audit_outcomes(runtime) == ["enqueued", "enqueued"]
    assert limit_events(runtime) == []


async def test_redelivery_attempt_limit(runtime, client):
    last = await spend_every_attempt(runtime, client)

    again = await deliver(client, fixture_body("pr_opened"))

    assert again.status_code == 202
    assert again.json()["data"] == {"job_id": last, "duplicate": True}
    assert len(await rows(runtime, "jobs")) == runtime.jobs.max_attempts == 5
    [row] = await rows(runtime, "deliveries")
    assert (row["job_id"], row["received_count"]) == (last, 6)
    [event] = limit_events(runtime)
    assert (event.actor, event.run_id) == ("system", last)
    assert event.payload == {"run_id": last, "stage": "FAILED", "attempt": 0, "attempt_no": 5}


async def test_new_delivery_id_at_attempt_limit_is_audited(runtime, client):
    last = await spend_every_attempt(runtime, client)

    other = await deliver(client, fixture_body("pr_opened"), delivery="d-2")

    assert other.json()["data"] == {"job_id": last, "duplicate": True}
    assert [event.run_id for event in limit_events(runtime)] == [last]


async def test_live_last_attempt_is_not_reported_as_limit(runtime, client):
    job_id = await first_run(client)
    for _ in range(runtime.jobs.max_attempts - 1):
        await drive(runtime.jobs, job_id, "SNAPSHOTTING", "FAILED")
        job_id = await first_run(client)

    again = await deliver(client, fixture_body("pr_opened"))

    assert again.json()["data"] == {"job_id": job_id, "duplicate": True}
    assert limit_events(runtime) == []


async def test_older_delivery_resolves_to_the_latest_attempt(runtime, client):
    first = await first_run(client, "d-1")
    await drive(runtime.jobs, first, "SNAPSHOTTING", "FAILED")
    second = await first_run(client, "d-2")

    again = await deliver(client, fixture_body("pr_opened"), delivery="d-1")

    assert again.json()["data"] == {"job_id": second, "duplicate": True}
    counts = {r["delivery_id"]: (r["job_id"], r["received_count"]) for r in
              await rows(runtime, "deliveries")}  # fmt: skip
    assert counts == {"d-1": (second, 2), "d-2": (second, 1)}


async def test_reused_delivery_id_stays_on_its_first_job_key(runtime, client):
    """A known id sent with another payload retries its own job, never starts the other one."""
    first = await first_run(client)
    await drive(runtime.jobs, first, "SNAPSHOTTING", "FAILED")

    reused = await deliver(client, edited("pr_opened", "number", 8))

    job = await runtime.jobs.get(reused.json()["data"]["job_id"])
    assert (job.pr_number, job.attempt_no) == (7, 2)
    assert {row["pr_number"] for row in await rows(runtime, "jobs")} == {7}


async def test_concurrent_same_delivery_one_job(runtime, client):
    body = fixture_body("pr_opened")

    responses = await asyncio.gather(*(deliver(client, body) for _ in range(20)))

    data = [r.json()["data"] for r in responses]
    assert {r.status_code for r in responses} == {202}
    assert len({d["job_id"] for d in data}) == 1
    assert [d["duplicate"] for d in data].count(False) == 1
    assert len(await rows(runtime, "jobs")) == 1
    [row] = await rows(runtime, "deliveries")
    assert row["received_count"] == 20


async def test_concurrent_redeliveries_after_failed_one_new_attempt(runtime, client):
    first = await first_run(client)
    await drive(runtime.jobs, first, "SNAPSHOTTING", "FAILED")
    body = fixture_body("pr_opened")

    responses = await asyncio.gather(*(deliver(client, body) for _ in range(20)))

    data = [r.json()["data"] for r in responses]
    assert len({d["job_id"] for d in data}) == 1
    assert [d["duplicate"] for d in data].count(False) == 1
    assert len(await rows(runtime, "jobs")) == 2


async def test_concurrent_reuse_of_delivery_id_one_job(runtime, client):
    """The same id on different payloads at once: still one job, as when sent one after another."""
    bodies = [edited("pr_opened", "number", number) for number in range(1, 9)]

    responses = await asyncio.gather(*(deliver(client, body) for body in bodies))

    assert len({r.json()["data"]["job_id"] for r in responses}) == 1
    assert len(await rows(runtime, "jobs")) == len(await rows(runtime, "deliveries")) == 1


async def test_redelivery_heals_when_recording_failed(runtime, client, monkeypatch):
    """Job first, delivery row second: a crash between them never loses or doubles a run."""

    def broken(*args, **kwargs):
        raise RuntimeError("audit write failed")

    body = fixture_body("pr_opened")
    with monkeypatch.context() as patch:
        patch.setattr(runtime.audit, "append_in", broken)
        with pytest.raises(RuntimeError):
            await deliver(client, body)
    assert await rows(runtime, "deliveries") == []

    again = await deliver(client, body)

    assert again.json()["data"]["duplicate"] is True
    [job] = await rows(runtime, "jobs")
    [row] = await rows(runtime, "deliveries")
    assert row["job_id"] == job["job_id"]


async def test_job_failing_during_resolution_is_not_reported_as_limit(runtime, client, monkeypatch):
    """Absorbed while live, failed a moment later: that was not the attempt limit."""
    job_id = await first_run(client)
    await drive(runtime.jobs, job_id, "SNAPSHOTTING")
    absorb = runtime.jobs.create_or_get

    async def absorb_then_fail(trigger):
        result = await absorb(trigger)
        await drive(runtime.jobs, job_id, "FAILED")
        return result

    monkeypatch.setattr(runtime.jobs, "create_or_get", absorb_then_fail)

    again = await deliver(client, fixture_body("pr_opened"))

    assert again.json()["data"] == {"job_id": job_id, "duplicate": True}
    assert limit_events(runtime) == []
