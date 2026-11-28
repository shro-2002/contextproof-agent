"""`run_reconcile` (COMPONENT_DESIGN C10, ruling 2026-11-28): reads that must run while halting."""

import asyncio
import inspect
import os

import pytest

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.domain.errors import ActionCancelled
from contextproof_agent.gitutil import run_git

DEADLINE_S = 5
SHORT_TIMEOUT_S = 0.01
GIT_TIMEOUT_S = 2


async def assert_times_out(caller: asyncio.Task) -> None:
    """The registry's own bound fired; a test-side timeout would not count."""
    done, _ = await asyncio.wait({caller}, timeout=DEADLINE_S)
    if not done:
        caller.cancel()
    assert done, "run_reconcile did not enforce its timeout"
    with pytest.raises(TimeoutError):
        caller.result()


async def git_pid(fifo, caller: asyncio.Task) -> int:
    """Block until the git subprocess is really running; fail, not hang, if it never starts."""
    reader = asyncio.create_task(asyncio.to_thread(fifo.read_text))
    await asyncio.wait({reader, caller}, timeout=DEADLINE_S, return_when=asyncio.FIRST_COMPLETED)
    if not reader.done():
        fifo.write_text("")  # releases the blocked reader thread
    written = await reader
    assert written, "git never started"
    return int(written)


class CountingState:
    def __init__(self, engaged: bool = False) -> None:
        self.engaged = engaged
        self.reads = 0

    async def __call__(self) -> tuple[bool, int]:
        self.reads += 1
        return self.engaged, 1 if self.engaged else 0


async def answer() -> str:
    return "read"


async def held(started: asyncio.Event, proceed: asyncio.Event) -> str:
    started.set()
    await proceed.wait()
    return "read"


@pytest.mark.parametrize("close", ["kill", "shutdown"])
async def test_runs_while_gate_closed(registry, close):
    if close == "kill":
        registry.cancel_all(1)
    else:
        registry.cancel_all_for_shutdown()

    assert await registry.run_reconcile(answer()) == "read"

    with pytest.raises(ActionCancelled):  # the gate itself stays closed
        await registry.run("model", answer())


async def test_runs_while_database_engaged_without_reading_it():
    state = CountingState(engaged=True)
    registry = InFlightRegistry(state)

    assert await registry.run_reconcile(answer()) == "read"
    assert state.reads == 0


@pytest.mark.parametrize("close", ["kill", "shutdown"])
async def test_neither_kill_nor_shutdown_cancels_it(registry, close):
    started, proceed = asyncio.Event(), asyncio.Event()
    caller = asyncio.create_task(registry.run_reconcile(held(started, proceed)))
    await asyncio.wait_for(started.wait(), DEADLINE_S)

    assert registry.pending() == []
    cancelled = registry.cancel_all(1) if close == "kill" else registry.cancel_all_for_shutdown()
    proceed.set()

    assert cancelled == 0
    assert await asyncio.wait_for(caller, DEADLINE_S) == "read"


async def test_nested_git_read_bypasses_the_closed_gate():
    """LocalForge reads call `run("git", ...)` from inside the reconciliation read."""
    state = CountingState(engaged=True)
    registry = InFlightRegistry(state)
    registry.cancel_all(1)
    seen: list = []

    async def git() -> str:
        seen.append(registry.pending())
        return "sha"

    async def forge_read() -> str:
        return await registry.run("git", git())

    assert await registry.run_reconcile(forge_read()) == "sha"
    assert seen == [[]] and state.reads == 0


@pytest.mark.parametrize("kind", ["forge_write", "model"])
async def test_only_git_reads_are_exempt_inside_it(registry, kind):
    registry.cancel_all(1)
    body = answer()

    async def read() -> str:
        return await registry.run(kind, body)

    with pytest.raises(ActionCancelled):
        await registry.run_reconcile(read())
    assert inspect.getcoroutinestate(body) == "CORO_CLOSED"


async def test_task_outliving_the_read_is_gated_again(registry):
    release = asyncio.Event()
    spawned: list[asyncio.Task] = []

    async def late() -> str:
        await release.wait()
        return await registry.run("git", answer())

    async def read() -> None:
        spawned.append(asyncio.create_task(late()))

    await registry.run_reconcile(read())
    registry.cancel_all(1)
    release.set()

    with pytest.raises(ActionCancelled):
        await asyncio.wait_for(spawned[0], DEADLINE_S)


async def test_calls_after_it_returns_are_gated(registry):
    registry.cancel_all(1)
    await registry.run_reconcile(answer())

    with pytest.raises(ActionCancelled):
        await registry.run("git", answer())


def test_default_timeout_is_ten_seconds(registry):
    assert inspect.signature(registry.run_reconcile).parameters["timeout_s"].default == 10


async def test_hung_read_is_cancelled_at_the_timeout(registry):
    cleaned = asyncio.Event()

    async def hang() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    await assert_times_out(
        asyncio.create_task(registry.run_reconcile(hang(), timeout_s=SHORT_TIMEOUT_S))
    )
    assert cleaned.is_set()
    assert asyncio.current_task().cancelling() == 0


async def test_timeout_kills_a_hung_git_read(registry, tmp_path):
    fifo = tmp_path / "started"
    os.mkfifo(fifo)
    await run_git(["init", "--quiet"], repo_dir=tmp_path)
    alias = f"!echo $$ > '{fifo}'; exec sleep 60"
    await run_git(["config", "alias.slow", alias], repo_dir=tmp_path)

    async def forge_read() -> bytes:
        return await registry.run("git", run_git(["slow"], repo_dir=tmp_path))

    registry.cancel_all(1)
    caller = asyncio.create_task(registry.run_reconcile(forge_read(), timeout_s=GIT_TIMEOUT_S))
    pid = await git_pid(fifo, caller)

    await assert_times_out(caller)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_read_errors_pass_through(registry):
    async def broken() -> None:
        raise OSError("forge unreachable")

    with pytest.raises(OSError, match="unreachable"):
        await registry.run_reconcile(broken())


async def test_cancelling_the_caller_still_cancels_the_read(registry):
    """Only the kill switch is ignored; an ordinary cancellation is not swallowed."""
    started, proceed = asyncio.Event(), asyncio.Event()
    caller = asyncio.create_task(registry.run_reconcile(held(started, proceed)))
    await asyncio.wait_for(started.wait(), DEADLINE_S)

    caller.cancel()

    with pytest.raises(asyncio.CancelledError):
        await caller
