"""InFlightRegistry edge cases: caller cancellation, clean-up, races and real processes."""

import asyncio
import os

import pytest

from contextproof_agent.domain.errors import ActionCancelled, ShutdownCancelled
from contextproof_agent.gitutil import run_git

DEADLINE_S = 5


async def test_second_cancel_never_interrupts_child_cleanup(registry, start, hang):
    cleaning, finish, cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def slow_cleanup(started: asyncio.Event) -> None:
        try:
            await hang(started)
        finally:
            cleaning.set()
            await finish.wait()
            cleaned.set()

    caller = await start(slow_cleanup)
    registry.cancel_all(1)
    await asyncio.wait_for(cleaning.wait(), DEADLINE_S)

    assert registry.cancel_all(2) == 0, "no child is cancelled twice"
    assert registry.cancel_all_for_shutdown() == 0
    finish.set()
    with pytest.raises(ActionCancelled) as err:
        await caller
    assert cleaned.is_set() and err.value.generation == 1
    assert not isinstance(err.value, ShutdownCancelled)


async def test_nested_git_process_is_killed_with_outer_child(registry, tmp_path):
    fifo = tmp_path / "started"
    os.mkfifo(fifo)
    await run_git(["init", "--quiet"], repo_dir=tmp_path)
    alias = f"!echo $$ > '{fifo}'; exec sleep 60"
    await run_git(["config", "alias.slow", alias], repo_dir=tmp_path)

    async def gateway_child() -> bytes:
        return await registry.run("git", run_git(["slow"], repo_dir=tmp_path))

    caller = asyncio.create_task(registry.run("forge_write", gateway_child()))
    # Opening the FIFO blocks until the git subprocess is really running.
    pid = int(await asyncio.wait_for(asyncio.to_thread(fifo.read_text), DEADLINE_S))
    assert len(registry.pending()) == 1

    registry.cancel_all(1)
    with pytest.raises(ActionCancelled):
        await asyncio.wait_for(caller, DEADLINE_S)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_task_outliving_its_child_registers_again(registry, hang):
    release = asyncio.Event()
    spawned: list[asyncio.Task] = []
    started = asyncio.Event()

    async def late() -> None:
        await release.wait()
        await registry.run("model", hang(started))

    async def child() -> None:
        spawned.append(asyncio.create_task(late()))

    await registry.run("model", child())
    release.set()
    await asyncio.wait_for(started.wait(), DEADLINE_S)

    assert registry.cancel_all(1) == 1
    with pytest.raises(ActionCancelled):
        await spawned[0]


async def test_cancelling_the_caller_stays_cancelled_error(registry, start, hang):
    killed = asyncio.Event()

    async def child(started: asyncio.Event) -> None:
        try:
            await hang(started)
        except asyncio.CancelledError:
            killed.set()
            raise

    caller = await start(child)
    caller.cancel()

    with pytest.raises(asyncio.CancelledError):
        await caller
    assert killed.is_set() and registry.pending() == []


async def test_caller_cancel_wins_over_registry_cancel(registry, start):
    caller = await start()
    registry.cancel_all(1)
    caller.cancel()

    with pytest.raises(asyncio.CancelledError):
        await caller


async def test_child_cancelling_itself_is_not_action_cancelled(registry):
    async def self_cancel() -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await registry.run("model", self_cancel())


async def test_child_swallowing_the_cancel_still_raises_action_cancelled(registry, start, hang):
    async def stubborn(started: asyncio.Event) -> str:
        try:
            await hang(started)
        except asyncio.CancelledError:
            return "pretend success"
        return "unreachable"

    caller = await start(stubborn)
    registry.cancel_all(1)

    with pytest.raises(ActionCancelled):
        await caller


async def test_child_failing_during_cancel_raises_action_cancelled_with_cause(
    registry, start, hang
):
    async def broken(started: asyncio.Event) -> None:
        try:
            await hang(started)
        finally:
            raise OSError("socket closed")

    caller = await start(broken)
    registry.cancel_all(1)

    with pytest.raises(ActionCancelled) as err:
        await caller
    assert isinstance(err.value.__cause__, OSError)


async def test_finished_child_is_not_reported_cancelled(registry):
    finishing = asyncio.Event()

    async def quick() -> str:
        finishing.set()
        return "sent"

    caller = asyncio.create_task(registry.run("forge_write", quick()))
    await asyncio.wait_for(finishing.wait(), DEADLINE_S)

    # The child has returned but its caller has not resumed yet.
    assert registry.cancel_all(1) == 0
    assert await caller == "sent"


async def test_cancel_before_child_first_runs(registry):
    ran: list[str] = []

    async def child() -> None:
        ran.append("ran")

    async def canceller() -> None:
        registry.cancel_all(1)

    caller = asyncio.create_task(registry.run("model", child()))
    killer = asyncio.create_task(canceller())

    with pytest.raises(ActionCancelled):
        await caller
    await killer
    assert ran == []
