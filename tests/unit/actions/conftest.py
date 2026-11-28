import asyncio

import pytest

from contextproof_agent.actions.inflight import InFlightRegistry

DEADLINE_S = 5


async def never_engaged() -> tuple[bool, int]:
    return False, 0


@pytest.fixture
def registry():
    return InFlightRegistry(never_engaged)


@pytest.fixture
def hang():
    """A child body that signals it is running and then never returns."""

    async def body(started: asyncio.Event) -> None:
        started.set()
        await asyncio.Event().wait()

    return body


@pytest.fixture
def start(registry, hang):
    """Run a child in a caller task and return once the child is executing."""

    async def run_child(body=hang, kind="model", label="") -> asyncio.Task:
        started = asyncio.Event()
        caller = asyncio.create_task(registry.run(kind, body(started), label=label))
        await asyncio.wait_for(started.wait(), DEADLINE_S)
        return caller

    return run_child
