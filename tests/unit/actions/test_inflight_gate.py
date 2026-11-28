"""Admission gate (ADR-024, KILL_SWITCH_DESIGN 3a). Races are held open with events."""

import asyncio
import inspect

import pytest

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.domain.errors import ActionCancelled, ShutdownCancelled

DEADLINE_S = 5


class KillState:
    """A `kill_state` fake: scripted answer, optionally held until `answer` is set."""

    def __init__(self) -> None:
        self.value = (False, 0)
        self.reads = 0
        self.reading = asyncio.Event()
        self.answer = asyncio.Event()
        self.answer.set()

    async def __call__(self) -> tuple[bool, int]:
        self.reads += 1
        value = self.value
        self.reading.set()
        await self.answer.wait()
        return value


@pytest.fixture
def state():
    return KillState()


@pytest.fixture
def gate(state):
    return InFlightRegistry(state)


class Body:
    """A coroutine that records whether its first line ever ran."""

    def __init__(self) -> None:
        self.started = False
        self.coro = self._run()

    async def _run(self) -> str:
        self.started = True
        return "ran"

    @property
    def closed_unstarted(self) -> bool:
        return not self.started and inspect.getcoroutinestate(self.coro) == "CORO_CLOSED"


async def assert_refused(gate, error=ActionCancelled) -> ActionCancelled:
    body = Body()
    with pytest.raises(error) as err:
        await gate.run("model", body.coro)
    assert type(err.value) is error
    assert body.closed_unstarted and gate.pending() == []
    return err.value


async def held_call(gate, state) -> tuple[asyncio.Task, Body]:
    """Start a call and stop it between the state read and the linearisation point."""
    state.answer.clear()
    body = Body()
    caller = asyncio.create_task(gate.run("model", body.coro))
    await asyncio.wait_for(state.reading.wait(), DEADLINE_S)
    return caller, body


async def test_closed_gate_refuses_until_reopened(gate):
    gate.cancel_all(4)

    refusal = await assert_refused(gate)
    assert (refusal.kind, refusal.generation) == ("model", 4)
    gate.reopen()
    assert await gate.run("model", Body().coro) == "ran"


async def test_engaged_read_refuses_without_consuming_the_generation(gate, state):
    started = asyncio.Event()

    async def hang() -> None:
        started.set()
        await asyncio.Event().wait()

    registered = asyncio.create_task(gate.run("model", hang()))
    await asyncio.wait_for(started.wait(), DEADLINE_S)
    state.value = (True, 3)

    body = Body()
    with pytest.raises(ActionCancelled) as err:
        await gate.run("model", body.coro)

    assert err.value.generation == 3 and body.closed_unstarted
    assert not registered.done() and len(gate.pending()) == 1
    assert gate.cancel_all(3) == 1, "the watcher must still cancel the registered child"
    with pytest.raises(ActionCancelled):
        await registered


async def test_stale_cancel_all_does_not_close_a_reopened_gate(gate):
    gate.cancel_all(2)
    gate.reopen()

    assert gate.cancel_all(2) == 0
    assert gate.cancel_all(1) == 0
    assert await gate.run("model", Body().coro) == "ran"


async def test_kill_during_state_read_refused_even_if_gate_reopened(gate, state):
    caller, body = await held_call(gate, state)

    gate.cancel_all(1)
    gate.reopen()
    state.answer.set()

    with pytest.raises(ActionCancelled) as err:
        await asyncio.wait_for(caller, DEADLINE_S)
    assert body.closed_unstarted and err.value.generation == 1


async def test_reopen_never_overrides_the_database(gate, state):
    state.value = (True, 7)
    gate.reopen()

    assert (await assert_refused(gate)).generation == 7


async def test_state_read_failure_fails_closed():
    async def broken() -> tuple[bool, int]:
        raise OSError("database is locked")

    registry = InFlightRegistry(broken)
    body = Body()

    with pytest.raises(OSError, match="locked"):
        await registry.run("forge_write", body.coro)
    assert body.closed_unstarted and registry.pending() == []


async def test_caller_cancelled_during_state_read_closes_coroutine(gate, state):
    caller, body = await held_call(gate, state)

    caller.cancel()

    with pytest.raises(asyncio.CancelledError):
        await caller
    assert body.closed_unstarted and gate.pending() == []


async def test_shutdown_refuses_and_reopen_cannot_undo_it(gate):
    gate.cancel_all_for_shutdown()
    await assert_refused(gate, ShutdownCancelled)
    gate.reopen()

    await assert_refused(gate, ShutdownCancelled)


async def test_shutdown_during_state_read_refused(gate, state):
    caller, body = await held_call(gate, state)

    gate.cancel_all_for_shutdown()
    state.answer.set()

    with pytest.raises(ShutdownCancelled):
        await asyncio.wait_for(caller, DEADLINE_S)
    assert body.closed_unstarted


async def test_kill_outranks_shutdown_for_a_refused_call(gate):
    """A killed run must become HALTED, never be left to resume after a restart."""
    gate.cancel_all_for_shutdown()
    gate.cancel_all(1)

    assert (await assert_refused(gate)).generation == 1


async def test_nested_call_inside_an_admitted_child_skips_the_gate(gate, state):
    async def outer() -> str:
        state.value = (True, 1)
        return await gate.run("git", Body().coro)

    assert await gate.run("forge_write", outer()) == "ran"
    assert state.reads == 1
