import asyncio

import pytest

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.control.killswitch import kill_state_reader
from contextproof_agent.store.control import ControlStore
from contextproof_agent.store.db import Database

DEADLINE_S = 5


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "control.db")
    database.migrate()
    yield database
    database.close()


@pytest.fixture
def inflight(db):
    return InFlightRegistry(kill_state_reader(ControlStore(db)))


@pytest.fixture
def pending_child():
    """Start a child that never returns; yield its caller task once it is running."""

    async def start(inflight: InFlightRegistry) -> asyncio.Task:
        started = asyncio.Event()

        async def hang() -> None:
            started.set()
            await asyncio.Event().wait()

        caller = asyncio.create_task(inflight.run("model", hang()))
        await asyncio.wait_for(started.wait(), DEADLINE_S)
        return caller

    return start
