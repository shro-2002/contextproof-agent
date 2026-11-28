"""A retryable and a permanent fault at every stage (AGENT_STATE_MACHINE T16 to T18)."""

import pytest

from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import ForgePermanentError, ForgeRetryableError
from contextproof_agent.runtime import wiring
from contextproof_agent.runtime.state_machine import STAGE_STATES, RunState
from tests.helpers.builders import SECRET, make_snapshot, make_trigger
from tests.helpers.clock import FrozenClock
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider

LONGER_THAN_ANY_BACKOFF_S = 60


class Faulty:
    """A real stage that raises the queued errors before running."""

    def __init__(self, stage, errors: list[Exception]) -> None:
        self.name = stage.name
        self.stage = stage
        self.errors = errors

    async def run(self, ctx):
        if self.errors:
            raise self.errors.pop(0)
        return await self.stage.run(ctx)


@pytest.fixture
def boot(tmp_path, monkeypatch):
    built = []

    def start(failing: str, errors: list[Exception]):
        stages = tuple(
            Faulty(stage, errors if stage.name == failing else []) for stage in wiring.STAGES
        )
        monkeypatch.setattr(wiring, "STAGES", stages)
        settings = load_settings(
            {
                "GITHUB_WEBHOOK_SECRET": SECRET,
                "CPA_DB_PATH": str(tmp_path / "fault.db"),
                "CPA_ACTION_GRACE_MS": "0",
            }
        )
        runtime = wiring.build_runtime(
            settings, forge=FakeForge(make_snapshot()), provider=ScriptedProvider()
        )
        runtime.db.now = clock = FrozenClock()
        built.append(runtime)
        return runtime, clock

    yield start
    for runtime in built:
        runtime.close()


@pytest.mark.parametrize("stage", STAGE_STATES)
async def test_fault_injection_every_stage(boot, stage):
    runtime, clock = boot(stage, [ForgeRetryableError("later"), ForgeRetryableError("again")])
    job_id, _ = await runtime.jobs.create_or_get(make_trigger())

    for attempt in (1, 2):
        assert await runtime.worker.run_once()
        job = await runtime.jobs.get(job_id)
        assert (job.state, job.resume_stage, job.attempt) == (RunState.RETRY_WAIT, stage, attempt)
        assert not await runtime.worker.run_once()  # not due yet
        clock.advance(LONGER_THAN_ANY_BACKOFF_S)
    assert await runtime.worker.run_once()

    assert (await runtime.jobs.get(job_id)).state == RunState.DONE
    scheduled = [e for e in runtime.audit.events if e.type == "run.retry_scheduled"]
    assert [e.payload["stage"] for e in scheduled] == [stage, stage]


@pytest.mark.parametrize("stage", STAGE_STATES)
async def test_third_retryable_error_fails_the_run(boot, stage):
    runtime, clock = boot(stage, [ForgeRetryableError("later") for _ in range(3)])
    job_id, _ = await runtime.jobs.create_or_get(make_trigger())

    for _ in range(3):
        await runtime.worker.run_once()
        clock.advance(LONGER_THAN_ANY_BACKOFF_S)

    job = await runtime.jobs.get(job_id)
    assert (job.state, job.reason_code) == (RunState.FAILED, "FORGE_RETRYABLE")


@pytest.mark.parametrize("stage", STAGE_STATES)
async def test_permanent_fault_fails_with_error_statuses(boot, stage):
    runtime, _ = boot(stage, [ForgePermanentError("no")])
    job_id, _ = await runtime.jobs.create_or_get(make_trigger())

    await runtime.worker.run_once()

    job = await runtime.jobs.get(job_id)
    assert (job.state, job.reason_code) == (RunState.FAILED, "FORGE_PERMANENT")
    errors = [a["context"] for n, a in runtime.forge.writes if a.get("state") == "error"]
    assert errors == ["contextproof/memory", "contextproof/policy-guard"]
