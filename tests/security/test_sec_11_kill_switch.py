"""SEC-11 kill switch, the WP-09 parts: d, f, g, i, l and admission; b and h are in `_cli`.

a and c arrive with WP-12, e and k with WP-10, j with WP-P1a, m with WP-14, n with WP-21.
"""

import asyncio
import inspect
import os
import sys

import pytest

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import load_settings
from contextproof_agent.control.killswitch import KillSwitch, kill_state_reader
from contextproof_agent.control.watcher import ControlWatcher
from contextproof_agent.domain.errors import ActionCancelled
from contextproof_agent.domain.models import ActionProposal, ActionType
from contextproof_agent.runtime.state_machine import RunState
from contextproof_agent.runtime.wiring import Runtime, build_runtime
from tests.helpers.builders import HEAD_SHA, SECRET, make_snapshot, make_trigger
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider
from tests.helpers.store import drive

DEADLINE_S = 5
CANCEL_BOUND_S = 1.0
SUBPROCESS_DEADLINE_S = 15
CLI = "import sys; from contextproof_agent.cli import main; sys.exit(main(sys.argv[1:]))"


class Gate(asyncio.Event):
    """A forge or model gate that also reports when somebody is blocked on it."""

    def __init__(self) -> None:
        super().__init__()
        self.reached = asyncio.Event()

    async def wait(self) -> bool:
        self.reached.set()
        return await super().wait()


class HangingProvider(ScriptedProvider):
    def __init__(self) -> None:
        super().__init__()
        self.gate = Gate()

    async def classify(self, req, *, model: str, timeout_s: float):
        await self.gate.wait()
        return await super().classify(req, model=model, timeout_s=timeout_s)


def boot(tmp_path, provider=None) -> Runtime:
    env = {"GITHUB_WEBHOOK_SECRET": SECRET, "CPA_DB_PATH": str(tmp_path / "sec11.db")}
    return build_runtime(
        load_settings(env),
        forge=FakeForge(make_snapshot()),
        provider=provider or ScriptedProvider(),
    )


@pytest.fixture
def runtime(tmp_path):
    built = boot(tmp_path)
    yield built
    built.close()


def status_proposal() -> ActionProposal:
    params = {"sha": HEAD_SHA, "context": "contextproof/memory", "state": "success"}
    return ActionProposal(
        action_type=ActionType.SET_STATUS,
        idempotency_key="sec11-status",
        params=params | {"description": "ok"},
    )


async def test_sec_11d_restart_while_engaged_claims_nothing(tmp_path):
    first = boot(tmp_path)
    job_id, _ = await first.jobs.create_or_get(make_trigger())
    await first.killswitch.engage("before restart", "operator")
    first.close()

    second = boot(tmp_path)
    try:
        assert await second.killswitch.engaged()
        assert not await second.worker.run_once()
        assert (await second.jobs.get(job_id)).state == RunState.QUEUED
        assert second.forge.writes == []
    finally:
        second.close()


async def test_sec_11f_pending_forge_write_cancelled_under_one_second(runtime):
    job_id, _ = await runtime.jobs.create_or_get(make_trigger())
    gate = runtime.forge.before_send["set_status"] = Gate()
    call = asyncio.create_task(runtime.gateway.execute(job_id, status_proposal()))
    await asyncio.wait_for(gate.reached.wait(), DEADLINE_S)

    await runtime.killswitch.engage("stop", "operator")

    with pytest.raises(ActionCancelled):
        await asyncio.wait_for(call, CANCEL_BOUND_S)
    gate.set()
    assert runtime.forge.writes == [], "a cancelled call must not complete later"


async def test_sec_11_kill_during_model_call_stops_every_write(tmp_path):
    provider = HangingProvider()
    runtime = boot(tmp_path, provider)
    try:
        job_id, _ = await runtime.jobs.create_or_get(make_trigger())
        worker = asyncio.create_task(runtime.worker.run_once())
        await asyncio.wait_for(provider.gate.reached.wait(), DEADLINE_S)

        await runtime.killswitch.engage("mid-run", "operator")

        # The worker task survives; WP-11 owns turning this run into HALTED.
        assert await asyncio.wait_for(worker, CANCEL_BOUND_S) is True
        assert runtime.forge.writes == []
        assert (await runtime.jobs.get(job_id)).state != RunState.DONE
    finally:
        runtime.close()


async def test_sec_11g_release_does_not_resume_halted_run(runtime):
    job_id, _ = await runtime.jobs.create_or_get(make_trigger())
    await drive(runtime.jobs, job_id, RunState.SNAPSHOTTING)
    await runtime.killswitch.engage("stop", "operator")
    await drive(runtime.jobs, job_id, RunState.HALTED)

    await runtime.killswitch.release("resume", "operator")

    assert not await runtime.worker.run_once()
    assert (await runtime.jobs.get(job_id)).state == RunState.HALTED
    assert runtime.forge.writes == []


async def test_sec_11i_engage_and_release_audited_with_actor_and_reason(runtime):
    await runtime.killswitch.engage("why stop", "operator")
    await runtime.killswitch.release("why go", "operator")

    assert [(e.type, e.actor, e.payload["reason"]) for e in runtime.audit.events] == [
        ("control.kill_engaged", "operator", "why stop"),
        ("control.kill_released", "operator", "why go"),
    ]


async def test_sec_11l_api_engage_and_watcher_give_one_cancellation(runtime):
    watcher = ControlWatcher(runtime.control, runtime.inflight)
    job_id, _ = await runtime.jobs.create_or_get(make_trigger())
    gate = runtime.forge.before_send["set_status"] = Gate()
    call = asyncio.create_task(runtime.gateway.execute(job_id, status_proposal()))
    await asyncio.wait_for(gate.reached.wait(), DEADLINE_S)

    await runtime.killswitch.engage("api", "operator")

    assert await watcher.poll_once() == 0
    with pytest.raises(ActionCancelled):
        await asyncio.wait_for(call, CANCEL_BOUND_S)


class Body:
    """Stands for a model call; `started` is set by its first line."""

    def __init__(self) -> None:
        self.started = False
        self.coro = self._run()

    async def _run(self) -> str:
        self.started = True
        return "ran"


async def assert_refused(inflight: InFlightRegistry) -> None:
    body = Body()
    with pytest.raises(ActionCancelled):
        await inflight.run("model", body.coro)
    assert not body.started and inspect.getcoroutinestate(body.coro) == "CORO_CLOSED"
    assert inflight.pending() == []


async def test_admission_refused_while_engaged_body_never_runs(runtime):
    job_id, _ = await runtime.jobs.create_or_get(make_trigger())
    await runtime.killswitch.engage("stop", "operator")

    await assert_refused(runtime.inflight)
    with pytest.raises(ActionCancelled):
        await runtime.gateway.execute(job_id, status_proposal())
    assert runtime.forge.writes == []


async def test_engage_between_state_read_and_registration_refused(runtime):
    read, proceed = asyncio.Event(), asyncio.Event()
    real_read = kill_state_reader(runtime.control)

    async def held_read() -> tuple[bool, int]:
        state = await real_read()
        read.set()
        await proceed.wait()
        return state

    inflight = InFlightRegistry(held_read)
    switch = KillSwitch(runtime.control, inflight, AuditLog(runtime.db))
    body = Body()
    call = asyncio.create_task(inflight.run("model", body.coro))
    await asyncio.wait_for(read.wait(), DEADLINE_S)  # it saw "released"

    await switch.engage("in the window", "operator")
    proceed.set()

    with pytest.raises(ActionCancelled):
        await asyncio.wait_for(call, DEADLINE_S)
    assert not body.started and inflight.pending() == []


async def cli_kill(runtime: Runtime, cwd) -> None:
    env = os.environ | {"CPA_DB_PATH": str(runtime.settings.db_path), "CPA_MODE": "local"}
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", CLI, "kill", "--reason", "other process",
        cwd=cwd, env=env, stdout=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    assert await asyncio.wait_for(process.wait(), SUBPROCESS_DEADLINE_S) == 0


async def test_cross_process_kill_refuses_new_and_cancels_registered(runtime, tmp_path):
    started = asyncio.Event()

    async def hang() -> None:
        started.set()
        await asyncio.Event().wait()

    registered = asyncio.create_task(runtime.inflight.run("model", hang()))
    await asyncio.wait_for(started.wait(), DEADLINE_S)
    await cli_kill(runtime, tmp_path)

    body = Body()  # no watcher has ticked yet
    with pytest.raises(ActionCancelled):
        await runtime.inflight.run("model", body.coro)
    assert not body.started and not registered.done()

    assert await ControlWatcher(runtime.control, runtime.inflight).poll_once() == 1
    with pytest.raises(ActionCancelled):
        await asyncio.wait_for(registered, CANCEL_BOUND_S)


async def test_release_reopens_and_restart_closes_admission(tmp_path):
    first = boot(tmp_path)
    await first.killswitch.engage("stop", "operator")
    await assert_refused(first.inflight)
    await first.killswitch.release("go", "operator")
    assert await first.inflight.run("model", Body().coro) == "ran"
    await first.killswitch.engage("stop before restart", "operator")
    first.close()

    second = boot(tmp_path)
    try:
        await assert_refused(second.inflight)  # before any watcher tick
        # Released behind the process's back: only the startup close still refuses.
        await second.control.release("cli resume", "operator")
        await assert_refused(second.inflight)
        await ControlWatcher(second.control, second.inflight).poll_once()
        assert await second.inflight.run("model", Body().coro) == "ran"
        assert asyncio.current_task().cancelling() == 0
    finally:
        second.close()


def test_startup_close_needs_no_running_loop(tmp_path):
    first = boot(tmp_path)
    asyncio.run(first.killswitch.engage("stop", "operator"))
    first.close()

    second = boot(tmp_path)
    try:
        asyncio.run(second.control.release("cli resume", "operator"))
        asyncio.run(assert_refused(second.inflight))
    finally:
        second.close()
