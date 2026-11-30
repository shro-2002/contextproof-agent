"""The kill switch halts runs that are not executing, and release never resumes them (T19, K5).

D2: a waiting or interrupted run ends HALTED. D3: an action a crash interrupted gets its true
outcome while the switch is still engaged, from reads only.
"""

import json

import pytest

from contextproof_agent.actions.reconcile import expected_content
from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import ForgeRetryableError
from contextproof_agent.domain.models import PlanOutput
from contextproof_agent.runtime import wiring
from contextproof_agent.runtime.state_machine import RunState
from tests.helpers.builders import HEAD_SHA, SECRET, make_snapshot, make_trigger
from tests.helpers.clock import FrozenClock
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider

LONGER_THAN_ANY_BACKOFF_S = 60
OTHER_SHA = "e" * 40
BRANCH = "contextproof/repair/pr-7-bbbbbbb"


class Crash(BaseException):
    """The process dies: nothing in the worker catches it, so the run stays in its stage."""


class Hooked:
    def __init__(self, stage, hooks: dict) -> None:
        self.name = stage.name
        self.stage = stage
        self.hooks = hooks

    async def run(self, ctx):
        if hook := self.hooks.pop(self.name, None):
            await hook(ctx)
        return await self.stage.run(ctx)


@pytest.fixture
def boot(tmp_path, monkeypatch):
    built, hooks = [], {}
    stages = tuple(Hooked(stage, hooks) for stage in wiring.STAGES)
    monkeypatch.setattr(wiring, "STAGES", stages)
    env = {
        "GITHUB_WEBHOOK_SECRET": SECRET,
        "CPA_DB_PATH": str(tmp_path / "halt.db"),
        "CPA_ACTION_GRACE_MS": "0",
    }

    def start(forge=None):
        runtime = wiring.build_runtime(
            load_settings(env),
            forge=forge or FakeForge(make_snapshot()),
            provider=ScriptedProvider(),
        )
        built.append(runtime)
        return runtime

    def restart(runtime):
        built.remove(runtime)
        runtime.close()
        return start(runtime.forge)

    start.hooks, start.restart = hooks, restart
    yield start
    for runtime in built:
        runtime.close()


def raising(error: BaseException):
    async def hook(ctx):
        raise error

    return hook


async def enqueue(runtime, **trigger) -> str:
    return (await runtime.jobs.create_or_get(make_trigger(**trigger)))[0]


async def state_of(runtime, job_id: str) -> str:
    return (await runtime.jobs.get(job_id)).state


async def waiting_for_retry(boot, runtime) -> str:
    job_id = await enqueue(runtime)
    boot.hooks["EVIDENCE"] = raising(ForgeRetryableError("later"))
    await runtime.worker.run_once()
    assert await state_of(runtime, job_id) == RunState.RETRY_WAIT
    return job_id


async def crashed_in(boot, runtime, stage: str) -> str:
    job_id = await enqueue(runtime)
    boot.hooks[stage] = raising(Crash())
    with pytest.raises(Crash):
        await runtime.worker.run_once()
    assert await state_of(runtime, job_id) == stage
    return job_id


async def assert_stays_halted(runtime, job_id: str) -> None:
    """After a release, even once any retry is due, nothing resumes and nothing is written."""
    writes = list(runtime.forge.writes)
    clock = FrozenClock("2030-01-01T00:00:00Z")
    runtime.db.now = clock
    for _ in range(2):
        clock.advance(LONGER_THAN_ANY_BACKOFF_S)
        assert not await runtime.worker.run_once()
    assert await state_of(runtime, job_id) == RunState.HALTED
    assert runtime.forge.writes == writes


def halted_events(runtime, job_id: str) -> list:
    return [e for e in runtime.audit.events if e.type == "run.halted" and e.run_id == job_id]


async def test_engage_halts_retry_wait_run(boot):
    runtime = boot()
    job_id = await waiting_for_retry(boot, runtime)

    await runtime.killswitch.engage("stop", "operator")
    assert not await runtime.worker.run_once()

    assert await state_of(runtime, job_id) == RunState.HALTED
    assert len(halted_events(runtime, job_id)) == 1
    await runtime.killswitch.release("go", "operator")
    await assert_stays_halted(runtime, job_id)
    assert runtime.forge.writes == []


async def test_release_before_the_worker_looks_still_halts(boot):
    runtime = boot()
    job_id = await waiting_for_retry(boot, runtime)

    await runtime.killswitch.engage("stop", "operator")
    await runtime.killswitch.release("go", "operator")

    await assert_stays_halted(runtime, job_id)


async def test_kill_and_release_during_a_stage_halts_at_the_boundary(boot):
    runtime = boot()
    job_id = await enqueue(runtime)

    async def kill_and_release(ctx):
        await runtime.killswitch.engage("stop", "operator")
        await runtime.killswitch.release("go", "operator")

    boot.hooks["EVIDENCE"] = kill_and_release
    await runtime.worker.run_once()

    assert await state_of(runtime, job_id) == RunState.HALTED
    assert runtime.forge.writes == []


@pytest.mark.parametrize("stage", ["SNAPSHOTTING", "ACTING", "REPORTING"])
async def test_crash_interrupted_run_killed_while_down_never_resumes(boot, stage):
    first = boot()
    job_id = await crashed_in(boot, first, stage)
    # The CLI writes the same database while no worker runs.
    await first.killswitch.engage("server down", "operator")
    await first.killswitch.release("go", "operator")

    second = boot.restart(first)

    await assert_stays_halted(second, job_id)


async def test_engaged_startup_halts_interrupted_run(boot):
    first = boot()
    started = await crashed_in(boot, first, "REPORTING")
    queued = await enqueue(first, head_sha=OTHER_SHA, pr_number=8)
    await first.killswitch.engage("stop", "operator")
    second = boot.restart(first)
    writes = list(second.forge.writes)

    assert not await second.worker.run_once()

    assert await state_of(second, started) == RunState.HALTED
    assert await state_of(second, queued) == RunState.QUEUED
    assert second.forge.writes == writes


async def test_queued_job_runs_after_release(boot):
    """Never started, so never halted: queued before or during the kill (KSD section 3)."""
    runtime = boot()
    before = await enqueue(runtime)
    await runtime.killswitch.engage("stop", "operator")
    during = await enqueue(runtime, pr_number=8)
    assert not await runtime.worker.run_once()
    assert await state_of(runtime, before) == await state_of(runtime, during) == RunState.QUEUED

    await runtime.killswitch.release("go", "operator")
    assert await runtime.worker.run_once()

    # Jobs created in the same millisecond run in either order; one per pass.
    states = {await state_of(runtime, before), await state_of(runtime, during)}
    assert states == {RunState.DONE, RunState.QUEUED}
    assert await runtime.worker.run_once()
    assert await state_of(runtime, before) == await state_of(runtime, during) == RunState.DONE


async def interrupted_dispatch(boot, runtime, *, took_effect: bool):
    """A crash between `sent=1` and the recorded outcome of the repair branch."""
    job_id = await crashed_in(boot, runtime, "ACTING")
    plan = await runtime.jobs.stage_output(job_id, "PLANNING", PlanOutput)
    branch = plan.proposals[0]
    params = branch.params | expected_content(branch.action_type, branch.params)
    await runtime.actions.mark_attempted(
        branch.idempotency_key, job_id=job_id, action_type=branch.action_type, params=params
    )
    await runtime.actions.mark_sent(branch.idempotency_key)
    if took_effect:
        files = json.loads(branch.params["files"])
        await runtime.forge.create_repair_branch(None, BRANCH, HEAD_SHA, files, "crash")
        sha = runtime.forge.refs[BRANCH]
        for ref in (sha, HEAD_SHA):
            runtime.forge.files |= {(ref, path): text for path, text in files.items()}
    runtime.forge.writes.clear()
    return job_id, branch.idempotency_key


@pytest.mark.parametrize(
    ("took_effect", "status"), [(True, "executed"), (False, "failed")], ids=["effect", "none"]
)
async def test_interrupted_action_recorded_while_engaged_without_a_write(boot, took_effect, status):
    first = boot()
    job_id, key = await interrupted_dispatch(boot, first, took_effect=took_effect)
    await first.killswitch.engage("stop", "operator")
    second = boot.restart(first)

    assert not await second.worker.run_once()

    assert await second.control.get() and await second.killswitch.engaged()
    row = await second.actions.get(key)
    assert row.status == status
    assert (row.forge_ref is not None) == took_effect
    outcomes = [e for e in second.audit.events if e.type == "action.outcome"]
    assert [(e.run_id, e.payload["status"]) for e in outcomes] == [(job_id, status)]
    assert await state_of(second, job_id) == RunState.HALTED
    assert second.forge.writes == []
    await second.killswitch.release("go", "operator")
    await assert_stays_halted(second, job_id)


async def test_run_halts_even_if_reconciliation_fails(boot, monkeypatch):
    first = boot()
    job_id, _ = await interrupted_dispatch(boot, first, took_effect=False)
    await first.killswitch.engage("stop", "operator")
    second = boot.restart(first)

    async def broken(key):
        raise RuntimeError("database trouble")

    monkeypatch.setattr(second.gateway, "reconcile", broken)
    await second.worker.run_once()

    assert await state_of(second, job_id) == RunState.HALTED
