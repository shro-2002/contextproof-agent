"""InFlightRegistry (COMPONENT_DESIGN C10, ADR-019). Synchronised by events, never by sleeps."""

import asyncio

import pytest

from contextproof_agent.actions.inflight import PendingCall
from contextproof_agent.domain.errors import ActionCancelled, ShutdownCancelled
from contextproof_agent.store.control import ControlStore
from contextproof_agent.store.db import Database

DEADLINE_S = 5


async def test_result_and_errors_pass_through(registry):
    async def answer() -> int:
        return 42

    async def boom() -> None:
        raise ValueError("boom")

    assert await registry.run("model", answer()) == 42
    with pytest.raises(ValueError, match="boom"):
        await registry.run("model", boom())
    assert registry.pending() == []


async def test_pending_lists_kind_and_label_until_done(registry, start):
    caller = await start(kind="forge_write", label="open_pull_request")

    assert registry.pending() == [PendingCall(kind="forge_write", label="open_pull_request")]
    registry.cancel_all(1)
    with pytest.raises(ActionCancelled):
        await caller
    assert registry.pending() == []


async def test_worker_task_never_cancelled(registry, hang):
    survived = asyncio.Event()
    started = asyncio.Event()
    caught: list[ActionCancelled] = []

    async def worker() -> str:
        try:
            await registry.run("forge_write", hang(started))
        except ActionCancelled as err:
            caught.append(err)
        await asyncio.sleep(0)  # a pending cancellation of this task would surface here
        survived.set()
        return "alive"

    task = asyncio.create_task(worker())
    await asyncio.wait_for(started.wait(), DEADLINE_S)

    assert registry.cancel_all(3) == 1
    assert await asyncio.wait_for(task, DEADLINE_S) == "alive"
    assert survived.is_set() and task.cancelling() == 0
    assert (caught[0].kind, caught[0].generation) == ("forge_write", 3)
    assert not isinstance(caught[0], ShutdownCancelled)


async def test_cancel_all_idempotent_per_generation(registry, start):
    first = await start()
    assert registry.cancel_all(1) == 1
    registry.reopen()
    later = await start()

    assert registry.cancel_all(1) == 0
    assert registry.cancel_all(0) == 0, "a stale generation cancels nothing"
    assert not later.done()
    assert registry.cancel_all(2) == 1
    for caller in (first, later):
        with pytest.raises(ActionCancelled):
            await caller


async def test_cancel_all_with_nothing_pending_still_marks_generation(registry, start):
    assert registry.cancel_all(1) == 0
    registry.reopen()
    caller = await start()

    assert registry.cancel_all(1) == 0
    registry.cancel_all(2)
    with pytest.raises(ActionCancelled):
        await caller


async def test_cancel_all_cancels_every_child(registry, start):
    callers = [await start(kind=kind) for kind in ("model", "git", "forge_write")]

    assert registry.cancel_all(1) == 3
    results = await asyncio.gather(*callers, return_exceptions=True)
    assert [(type(r), r.kind) for r in results] == [
        (ActionCancelled, "model"),
        (ActionCancelled, "git"),
        (ActionCancelled, "forge_write"),
    ]


async def test_shutdown_cancel_distinct_from_kill(registry, tmp_path, start):
    db = Database(tmp_path / "shutdown.db")
    db.migrate()
    try:
        control = ControlStore(db)
        before = await control.get()
        caller = await start()

        assert registry.cancel_all_for_shutdown() == 1
        with pytest.raises(ShutdownCancelled) as err:
            await caller

        assert (err.value.kind, err.value.generation) == ("model", 0)
        assert await control.get() == before
    finally:
        db.close()
    # ADR-024: nothing new registers after shutdown, so the later kill shows as the refusal.
    assert registry.cancel_all(1) == 0
    with pytest.raises(ActionCancelled) as killed:
        await registry.run("model", asyncio.sleep(0))
    assert not isinstance(killed.value, ShutdownCancelled), "shutdown consumes no generation"
    assert killed.value.generation == 1


async def test_child_deregistered_before_cleanup(registry, hang):
    seen: list = []
    started = asyncio.Event()

    async def worker() -> None:
        try:
            await registry.run("forge_write", hang(started))
        except ActionCancelled:
            seen.append(registry.pending())
            seen.append(registry.cancel_all(99))
            await asyncio.sleep(0)  # clean-up write: must not be cancelled
            seen.append("cleaned")

    task = asyncio.create_task(worker())
    await asyncio.wait_for(started.wait(), DEADLINE_S)
    registry.cancel_all(1)

    await asyncio.wait_for(task, DEADLINE_S)
    assert seen == [[], 0, "cleaned"]


async def test_nested_run_does_not_register_twice(registry, hang):
    inner_started = asyncio.Event()
    inner_killed = asyncio.Event()
    depth: list[int] = []

    async def inner() -> None:
        depth.append(len(registry.pending()))
        try:
            await hang(inner_started)
        except asyncio.CancelledError:
            inner_killed.set()
            raise

    async def outer() -> None:
        await registry.run("git", inner())

    caller = asyncio.create_task(registry.run("forge_write", outer()))
    await asyncio.wait_for(inner_started.wait(), DEADLINE_S)

    assert depth == [1]
    assert registry.cancel_all(1) == 1
    with pytest.raises(ActionCancelled) as err:
        await caller
    assert inner_killed.is_set() and err.value.kind == "forge_write"
