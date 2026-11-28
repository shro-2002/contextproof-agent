"""WP-10 integration: a kill during a pending write (AC5, AC8) and retries (AC16)."""

import asyncio

import pytest

from contextproof_agent.config import load_settings
from contextproof_agent.control.watcher import ControlWatcher
from contextproof_agent.domain.errors import ForgePermanentError
from contextproof_agent.runtime.state_machine import RunState
from contextproof_agent.runtime.wiring import build_runtime
from tests.helpers.builders import SECRET, make_snapshot, webhook_body
from tests.helpers.fake_forge import FakeForge
from tests.helpers.ingress import deliver
from tests.helpers.scripted_provider import ScriptedProvider

DEADLINE_S = 20
GRACE_MS = 500
BODY_ACTIONS = ["create_repair_branch", "open_pull_request"]


@pytest.fixture
def runtime(tmp_path):
    env = {
        "GITHUB_WEBHOOK_SECRET": SECRET,
        "CPA_DB_PATH": str(tmp_path / "offsets.db"),
        "CPA_ACTION_GRACE_MS": str(GRACE_MS),
    }
    built = build_runtime(
        load_settings(env), forge=FakeForge(make_snapshot()), provider=ScriptedProvider()
    )
    yield built
    built.close()


def events(runtime, kind: str) -> list:
    return [event for event in runtime.audit.events if event.type == kind]


async def queued_job(client, delivery: str) -> str:
    response = await deliver(client, webhook_body(), delivery=delivery)
    assert response.status_code == 202, response.text
    return response.json()["data"]["job_id"]


@pytest.mark.parametrize("offset_ms", [0, 100, 240])
async def test_kill_offsets_0_100_240ms(runtime, client, offset_ms):
    stop = asyncio.Event()
    watcher = asyncio.create_task(ControlWatcher(runtime.control, runtime.inflight).run(stop))
    try:
        job_id = await queued_job(client, "d-1")
        worker = asyncio.create_task(runtime.worker.run_once())
        async with asyncio.timeout(DEADLINE_S):
            while not events(runtime, "action.pending"):
                await asyncio.sleep(0.001)
        await asyncio.sleep(offset_ms / 1000)
        await runtime.killswitch.engage("offset", "operator")
        await asyncio.wait_for(worker, DEADLINE_S)

        outcomes = [e.payload for e in events(runtime, "action.outcome")]
        assert [(o["action_type"], o["status"]) for o in outcomes] == [
            ("create_repair_branch", "cancelled")
        ]
        assert runtime.forge.writes == [], f"offset {offset_ms} ms: nothing was sent"
        assert (await runtime.jobs.get(job_id)).state == RunState.HALTED

        await runtime.killswitch.release("resume", "operator")
        next_id = await queued_job(client, "d-2")
        assert next_id != job_id
        await asyncio.wait_for(runtime.worker.run_once(), DEADLINE_S)
        assert (await runtime.jobs.get(next_id)).state == RunState.DONE
    finally:
        stop.set()
        await watcher


async def test_redelivery_retry_no_duplicate_privileged_effects(runtime, client):
    """AC16: attempt 1 fails after the branch and PR; the same delivery is redelivered."""
    real_comment = runtime.forge.upsert_comment

    async def refused(*args) -> str:
        raise ForgePermanentError("refused", status=422)

    runtime.forge.upsert_comment = refused
    first = await queued_job(client, "d-1")
    await runtime.worker.run_once()
    assert (await runtime.jobs.get(first)).state == RunState.FAILED
    first_writes = [name for name, _ in runtime.forge.writes]
    assert first_writes[:2] == BODY_ACTIONS
    # A failed run may also set `error` statuses, best effort (ASM 4.5).
    assert set(first_writes[2:]) <= {"set_status"}

    runtime.forge.upsert_comment = real_comment
    second = await queued_job(client, "d-1")
    await runtime.worker.run_once()
    job = await runtime.jobs.get(second)

    assert (job.state, job.attempt_no) == (RunState.DONE, 2)
    retried = runtime.forge.writes[len(first_writes) :]
    assert [name for name, _ in retried] == ["upsert_comment", "set_status", "set_status"]
    comment = retried[0][1]["body"]
    assert second in comment and "attempt 2" in comment
    assert [state for state, _ in runtime.forge.statuses.values()] == ["success", "success"]
    outcomes = [e for e in events(runtime, "action.outcome") if e.run_id == second]
    assert [e.payload["status"] for e in outcomes][-2:] == ["executed", "executed"]
