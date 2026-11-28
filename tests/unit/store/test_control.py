import asyncio
import sqlite3
import sys
import threading

import pytest

from contextproof_agent.store.control import ControlStore
from contextproof_agent.store.db import Database

DEADLINE_S = 10
HOLD_S = 1.0
STILL_BLOCKED_S = 0.3
CLI_KILL = """
import asyncio, sys
from pathlib import Path
from contextproof_agent.store.control import ControlStore
from contextproof_agent.store.db import Database

async def main():
    store = ControlStore(Database(Path(sys.argv[1])))
    print("attempting", flush=True)
    print(await store.engage("cli kill", "operator"), flush=True)

asyncio.run(main())
"""


@pytest.fixture
def control(db):
    return ControlStore(db)


async def test_seeded_released(control):
    state = await control.get()
    assert (state.kill_switch, state.generation, state.changed_by) == ("released", 0, "startup")


async def test_engage_increments_generation_and_release_keeps_it(control, clock):
    assert await control.engage("first", "operator") == 1
    assert await control.engage("again", "breaker") == 2
    released = await control.release("ok", "operator")

    assert (released.kill_switch, released.generation, released.reason) == ("released", 2, "ok")
    assert released.changed_at == clock()
    assert await control.get() == released


async def test_unknown_actor_rejected(control):
    with pytest.raises(sqlite3.IntegrityError):
        await control.engage("x", "model")
    assert (await control.get()).kill_switch == "released"


@pytest.mark.parametrize("verb", ["engage", "release"])
async def test_hook_failure_rolls_back_control_change(control, verb):
    def hook(conn):
        raise RuntimeError("audit write failed")

    with pytest.raises(RuntimeError):
        await getattr(control, verb)("x", "operator", hook=hook)
    assert (await control.get()).reason is None


async def test_every_read_hits_the_database(control, db):
    assert (await control.get()).kill_switch == "released"
    other = Database(db.path, now=db.now)
    await ControlStore(other).engage("elsewhere", "operator")
    other.close()
    assert (await control.get()).kill_switch == "engaged"


async def test_cli_kill_visible_during_slow_write(control, db):
    started, release = threading.Event(), threading.Event()

    def slow_write(conn):
        started.set()
        assert release.wait(DEADLINE_S)

    writing = asyncio.create_task(db.write(slow_write))
    assert await asyncio.to_thread(started.wait, DEADLINE_S)
    assert (await asyncio.wait_for(control.get(), HOLD_S)).kill_switch == "released"
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-c", CLI_KILL, str(db.path), stdout=asyncio.subprocess.PIPE
    )
    assert await asyncio.wait_for(child.stdout.readline(), DEADLINE_S) == b"attempting\n"
    result = asyncio.create_task(child.stdout.readline())
    done, _ = await asyncio.wait({result}, timeout=STILL_BLOCKED_S)
    assert not done, "engage did not contend with the slow write"
    asyncio.get_running_loop().call_later(HOLD_S - STILL_BLOCKED_S, release.set)

    assert await asyncio.wait_for(result, DEADLINE_S) == b"1\n"
    assert await asyncio.wait_for(child.wait(), DEADLINE_S) == 0
    await writing
    assert (await control.get()).kill_switch == "engaged"
