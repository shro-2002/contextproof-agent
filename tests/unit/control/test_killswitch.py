"""KillSwitch (KILL_SWITCH_DESIGN section 3, DATA_ARCHITECTURE section 3)."""

import asyncio
import sqlite3

import pytest

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.audit.log import AuditLog
from contextproof_agent.control.killswitch import KillSwitch, kill_state_reader
from contextproof_agent.domain.errors import ActionCancelled, PolicyViolation
from contextproof_agent.runtime.state_machine import RunState
from contextproof_agent.store.control import ControlStore
from contextproof_agent.store.db import Database
from contextproof_agent.store.jobs import JobStore
from tests.helpers.builders import make_trigger
from tests.helpers.store import drive

DEADLINE_S = 5


def build(db: Database, registry: type[InFlightRegistry] = InFlightRegistry) -> KillSwitch:
    store = ControlStore(db)
    return KillSwitch(store, registry(kill_state_reader(store)), AuditLog(db))


async def assert_admission(switch: KillSwitch, *, is_open: bool) -> None:
    call = switch.inflight.run("model", asyncio.sleep(0, "ran"))
    if is_open:
        assert await call == "ran"
        return
    with pytest.raises(ActionCancelled):
        await call


@pytest.fixture
def switch(db):
    return build(db)


def events(switch: KillSwitch) -> list[tuple[str, str, dict]]:
    return [(e.type, e.actor, e.payload) for e in switch.audit.events]


async def test_engage_persists_increments_generation_and_audits(switch):
    assert not await switch.engaged()

    assert await switch.engage("test stop", "operator") == 1

    state = await switch.control_store.get()
    assert await switch.engaged()
    assert (state.generation, state.reason, state.changed_by) == (1, "test stop", "operator")
    assert events(switch) == [
        ("control.kill_engaged", "operator", {"reason": "test stop", "generation": 1})
    ]


async def test_engage_cancels_pending_child(switch, pending_child):
    caller = await pending_child(switch.inflight)

    await switch.engage("test", "operator")

    with pytest.raises(ActionCancelled) as err:
        await asyncio.wait_for(caller, DEADLINE_S)
    assert err.value.generation == 1


async def test_database_is_written_before_children_are_cancelled(db):
    seen: list[tuple[str, int]] = []

    class Spy(InFlightRegistry):
        def cancel_all(self, generation: int) -> int:
            with sqlite3.connect(db.path) as other:
                row = other.execute("SELECT kill_switch, generation FROM control_state").fetchone()
            seen.append(row)
            return super().cancel_all(generation)

    await build(db, Spy).engage("order", "operator")

    assert seen == [("engaged", 1)]


async def test_engage_twice_two_generations(switch):
    assert await switch.engage("first", "operator") == 1
    await assert_admission(switch, is_open=False)

    assert await switch.engage("second", "operator") == 2

    assert (await switch.control_store.get()).reason == "second"
    assert [payload["generation"] for _, _, payload in events(switch)] == [1, 2]
    await assert_admission(switch, is_open=False)


async def test_concurrent_engages_get_distinct_generations(switch):
    count = 20

    generations = await asyncio.gather(*(switch.engage(f"r{i}", "operator") for i in range(count)))

    assert sorted(generations) == list(range(1, count + 1))
    assert len(events(switch)) == count


async def test_breaker_actor_recorded(switch):
    await switch.engage("breaker:egress", "breaker")

    assert (await switch.control_store.get()).changed_by == "breaker"
    assert events(switch)[0][1] == "breaker"


async def test_release_audited_and_returns_state_without_cancelling(switch, pending_child):
    survivor = await pending_child(switch.inflight)
    # Written by another process, so the child admitted earlier is still running.
    await switch.control_store.engage("stop", "operator")

    state = await switch.release("resume work", "operator")

    assert (state.kill_switch, state.generation, state.reason) == ("released", 1, "resume work")
    assert not await switch.engaged()
    assert events(switch)[-1] == (
        "control.kill_released",
        "operator",
        {"reason": "resume work", "generation": 1},
    )
    assert not survivor.done()
    survivor.cancel()


async def test_release_reopens_admission(switch):
    await switch.engage("stop", "operator")
    await assert_admission(switch, is_open=False)

    await switch.release("go", "operator")

    await assert_admission(switch, is_open=True)


async def test_release_does_not_resume_halted(db, switch):
    jobs = JobStore(db)
    job_id, _ = await jobs.create_or_get(make_trigger())
    await drive(jobs, job_id, RunState.SNAPSHOTTING)
    await switch.engage("stop", "operator")
    await drive(jobs, job_id, RunState.HALTED)

    await switch.release("resume", "operator")

    assert (await jobs.get(job_id)).state == RunState.HALTED
    assert await jobs.next_runnable(db.now()) is None
    assert await jobs.non_terminal() == []


@pytest.mark.parametrize("reason", ["", "x" * 201])
@pytest.mark.parametrize("verb", ["engage", "release"])
async def test_reason_length_validation(switch, verb, reason, pending_child):
    caller = await pending_child(switch.inflight)

    with pytest.raises(PolicyViolation):
        await getattr(switch, verb)(reason, "operator")

    state = await switch.control_store.get()
    assert (state.generation, state.reason) == (0, None)
    assert events(switch) == [] and not caller.done()
    caller.cancel()


@pytest.mark.parametrize("reason", ["x", "x" * 200, "'; DROP TABLE control_state; --"])
async def test_boundary_and_hostile_reasons_stored_literally(switch, reason):
    await switch.engage(reason, "operator")

    assert (await switch.control_store.get()).reason == reason


async def test_unknown_actor_cannot_engage_or_cancel(switch, pending_child):
    caller = await pending_child(switch.inflight)

    with pytest.raises(sqlite3.IntegrityError):
        await switch.engage("x", "model")

    assert not await switch.engaged() and not caller.done()
    caller.cancel()


async def test_engaged_survives_restart(tmp_path):
    first = Database(tmp_path / "restart.db")
    first.migrate()
    await build(first).engage("before restart", "operator")
    first.close()

    second = Database(tmp_path / "restart.db")
    second.migrate()
    try:
        assert await build(second).engaged()
    finally:
        second.close()


async def test_engaged_is_never_cached(db, switch):
    assert not await switch.engaged()
    other = Database(db.path)
    await ControlStore(other).engage("elsewhere", "operator")
    other.close()

    assert await switch.engaged()


def break_audit(switch: KillSwitch, error: Exception) -> None:
    def fail(*args, **kwargs):
        raise error

    switch.audit.append_in = fail


async def test_audit_failure_never_prevents_engage(switch, caplog, pending_child):
    break_audit(switch, sqlite3.OperationalError("audit table gone"))
    caller = await pending_child(switch.inflight)

    assert await switch.engage("stop anyway", "operator") == 1

    assert await switch.engaged()
    with pytest.raises(ActionCancelled):
        await asyncio.wait_for(caller, DEADLINE_S)
    assert "audit" in caplog.text


async def test_audit_failure_keeps_switch_engaged_on_release(switch):
    await switch.engage("stop", "operator")
    break_audit(switch, sqlite3.OperationalError("audit table gone"))

    with pytest.raises(sqlite3.OperationalError):
        await switch.release("resume", "operator")

    assert await switch.engaged()
    await assert_admission(switch, is_open=False)


async def test_engage_fails_loudly_if_the_transaction_was_lost(switch):
    """SQLite can roll back by itself (disk full): engage must not then report success."""

    def rolled_back(conn, *args, **kwargs):
        conn.execute("ROLLBACK")
        raise sqlite3.OperationalError("database or disk is full")

    switch.audit.append_in = rolled_back

    with pytest.raises(sqlite3.OperationalError):
        await switch.engage("stop", "operator")

    assert not await switch.engaged()
