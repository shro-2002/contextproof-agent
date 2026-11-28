"""SEC-11 kill switch, the WP-09 parts: b, d, f, g, h, i, l (SECURITY_TEST_PLAN).

a and c arrive with WP-12, e and k with WP-10, j with WP-P1a, m with WP-14, n with WP-21.
"""

import asyncio

import pytest

from contextproof_agent.cli import main
from contextproof_agent.config import load_settings
from contextproof_agent.control.watcher import ControlWatcher
from contextproof_agent.domain.errors import ActionCancelled
from contextproof_agent.domain.models import ActionProposal, ActionType
from contextproof_agent.runtime.state_machine import RunState
from contextproof_agent.runtime.wiring import Runtime, build_runtime
from contextproof_agent.store.control import ControlStore
from contextproof_agent.store.db import Database
from tests.helpers.builders import HEAD_SHA, SECRET, make_snapshot, make_trigger
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider
from tests.helpers.store import drive

DEADLINE_S = 5
CANCEL_BOUND_S = 1.0
USAGE_EXIT = 2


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


@pytest.fixture
def cli_db(tmp_path, monkeypatch):
    path = tmp_path / "cli.db"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CPA_DB_PATH", str(path))
    monkeypatch.setenv("CPA_MODE", "local")
    return path


def stored_state(path):
    async def read():
        db = Database(path)
        try:
            return await ControlStore(db).get()
        finally:
            db.close()

    return asyncio.run(read())


def test_sec_11h_cli_kill_with_server_stopped(cli_db, capsys):
    assert main(["kill", "--reason", "x"]) == 0

    state = stored_state(cli_db)
    assert (state.kill_switch, state.generation, state.reason) == ("engaged", 1, "x")
    assert state.changed_by == "operator"
    assert "engaged (generation 1)" in capsys.readouterr().out


def test_sec_11b_cli_resume_releases(cli_db, capsys):
    main(["kill", "--reason", "stop"])

    assert main(["resume", "--reason", "go"]) == 0

    state = stored_state(cli_db)
    assert (state.kill_switch, state.generation, state.reason) == ("released", 1, "go")
    assert "halted runs stay halted" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["kill", "resume"])
@pytest.mark.parametrize("reason", ["", "x" * 201])
def test_sec_11_cli_rejects_bad_reason_without_changing_state(cli_db, capsys, command, reason):
    main(["kill", "--reason", "original"])

    assert main([command, "--reason", reason]) == USAGE_EXIT

    state = stored_state(cli_db)
    assert (state.kill_switch, state.generation, state.reason) == ("engaged", 1, "original")
    assert "1 to 200" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["kill", "resume"])
def test_sec_11_cli_requires_a_reason(cli_db, command):
    assert main([command]) == USAGE_EXIT
    assert not cli_db.exists()
