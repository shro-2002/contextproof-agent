"""Control watcher (ADR-017): a kill written by another process reaches running calls."""

import asyncio
import os
import sys
import time

import pytest

from contextproof_agent.audit.log import AuditLog
from contextproof_agent.control.killswitch import KillSwitch
from contextproof_agent.control.watcher import POLL_INTERVAL_S, ControlWatcher
from contextproof_agent.domain.errors import ActionCancelled
from contextproof_agent.store.control import ControlStore
from contextproof_agent.store.db import Database

DEADLINE_S = 15
LATENCY_BOUND_S = 1.0
FAST_POLL_S = 0.005
CLI_KILL = "import sys; from contextproof_agent.cli import main; sys.exit(main(sys.argv[1:]))"


class Running:
    """A watcher loop that is always stopped and awaited, even when a test fails."""

    def __init__(self, watcher: ControlWatcher) -> None:
        self.watcher = watcher
        self.stop = asyncio.Event()

    async def __aenter__(self) -> asyncio.Task:
        self.task = asyncio.create_task(self.watcher.run(self.stop))
        return self.task

    async def __aexit__(self, *exc) -> None:
        self.stop.set()
        await asyncio.wait_for(self.task, DEADLINE_S)


def test_default_poll_interval_is_250_ms():
    assert POLL_INTERVAL_S == 0.25


async def test_poll_ignores_released_switch(db, inflight, pending_child):
    watcher = ControlWatcher(ControlStore(db), inflight)
    caller = await pending_child(inflight)

    assert await watcher.poll_once() == 0
    store = ControlStore(db)
    await store.engage("stop", "operator")
    await store.release("go", "operator")

    assert await watcher.poll_once() == 0
    assert not caller.done()
    caller.cancel()


async def test_poll_cancels_once_per_generation(db, inflight, pending_child):
    store = ControlStore(db)
    watcher = ControlWatcher(store, inflight)
    first = await pending_child(inflight)
    await store.engage("stop", "operator")

    assert await watcher.poll_once() == 1
    assert await watcher.poll_once() == 0
    await store.release("go", "operator")
    assert await watcher.poll_once() == 0
    later = await pending_child(inflight)
    await store.engage("stop again", "operator")
    assert await watcher.poll_once() == 1

    for caller in (first, later):
        with pytest.raises(ActionCancelled):
            await caller


async def test_released_read_reopens_admission_after_a_cli_resume(db, inflight):
    other_process = ControlStore(db)
    watcher = ControlWatcher(ControlStore(db), inflight)
    await other_process.engage("stop", "operator")
    await watcher.poll_once()
    await other_process.release("go", "operator")
    with pytest.raises(ActionCancelled):  # the gate stays closed until the watcher looks
        await inflight.run("model", asyncio.sleep(0))

    await watcher.poll_once()

    assert await inflight.run("model", asyncio.sleep(0, "ran")) == "ran"


async def test_in_process_engage_then_watcher_cancels_once(db, inflight, pending_child):
    counts: list[int] = []
    original = inflight.cancel_all

    def counting(generation: int) -> int:
        counts.append(original(generation))
        return counts[-1]

    inflight.cancel_all = counting
    switch = KillSwitch(ControlStore(db), inflight, AuditLog(db))
    watcher = ControlWatcher(switch.control_store, inflight)
    caller = await pending_child(inflight)

    await switch.engage("api", "operator")
    await watcher.poll_once()

    assert counts == [1, 0]
    with pytest.raises(ActionCancelled):
        await caller


async def test_watcher_survives_a_read_failure(db, inflight, caplog, pending_child):
    class Flaky(ControlStore):
        failures = 1

        async def get(self):
            if self.failures:
                self.failures -= 1
                raise OSError("database is locked")
            return await super().get()

    store = Flaky(db)
    caller = await pending_child(inflight)
    await store.engage("stop", "operator")

    async with Running(ControlWatcher(store, inflight, FAST_POLL_S)):
        with pytest.raises(ActionCancelled):
            await asyncio.wait_for(caller, DEADLINE_S)

    assert "control watcher" in caplog.text


async def test_stop_ends_the_loop_without_waiting_for_the_interval(db, inflight):
    long_interval_s = 3600
    async with Running(ControlWatcher(ControlStore(db), inflight, long_interval_s)) as task:
        pass

    assert task.done() and task.exception() is None


async def test_watcher_latency_with_default_interval(db, inflight, record_property, pending_child):
    polled = asyncio.Event()

    class Signalling(ControlWatcher):
        async def poll_once(self) -> int:
            count = await super().poll_once()
            polled.set()
            return count

    caller = await pending_child(inflight)
    other = Database(db.path)
    try:
        async with Running(Signalling(ControlStore(db), inflight)):
            # Engage just after a poll, so the whole interval is part of the measurement.
            await asyncio.wait_for(polled.wait(), DEADLINE_S)
            await ControlStore(other).engage("elsewhere", "operator")
            committed = time.monotonic()
            with pytest.raises(ActionCancelled):
                await asyncio.wait_for(caller, DEADLINE_S)
            latency = time.monotonic() - committed
    finally:
        other.close()

    record_property("watcher_latency_ms", round(latency * 1000, 1))
    print(f"watcher latency: {latency * 1000:.1f} ms")
    assert latency < LATENCY_BOUND_S


async def test_watcher_cancels_after_cli_kill(db, inflight, tmp_path, pending_child):
    caller = await pending_child(inflight)
    env = os.environ | {"CPA_DB_PATH": str(db.path), "CPA_MODE": "local"}

    async with Running(ControlWatcher(ControlStore(db), inflight)):
        cli = await asyncio.create_subprocess_exec(
            sys.executable, "-c", CLI_KILL, "kill", "--reason", "from cli",
            cwd=tmp_path, env=env, stdout=asyncio.subprocess.PIPE,
        )  # fmt: skip
        # The CLI prints only after its commit, so the 1 s bound starts here.
        line = await asyncio.wait_for(cli.stdout.readline(), DEADLINE_S)
        with pytest.raises(ActionCancelled) as err:
            await asyncio.wait_for(caller, LATENCY_BOUND_S)
        assert await asyncio.wait_for(cli.wait(), DEADLINE_S) == 0

    assert b"engaged" in line and err.value.generation == 1
