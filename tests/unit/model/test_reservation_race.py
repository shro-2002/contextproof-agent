"""ADR-024: reservations under contention and cancellation (WP-16 AC12)."""

import asyncio
import multiprocessing
import threading

import pytest

from contextproof_agent.domain.errors import BudgetExceeded
from contextproof_agent.model.registry import MeteredProvider
from tests.helpers.builders import SECRET
from tests.unit.model.support import (
    SONNET,
    FakeProvider,
    classify_request,
    ledger,
    new_job,
    reserve_in_child,
)

ONE_CALL_CAP = "0.50"  # above one Sonnet reservation ($0.32), below two
LOCK_HOLD_S = 0.5


async def hold_write_lock(db):
    """Block the single write executor inside a transaction until the returned event is set."""
    locked, release = threading.Event(), threading.Event()

    def hold(conn):
        locked.set()
        release.wait(timeout=10)

    holder = asyncio.create_task(db.write(hold))
    await asyncio.to_thread(locked.wait, 10)
    return holder, release


async def test_cancel_while_reserving_never_dispatches_and_costs_nothing(
    db, audit, make_settings, job_id
):
    inner = FakeProvider()
    provider = MeteredProvider(inner, db, audit, make_settings())
    holder, release = await hold_write_lock(db)
    call = asyncio.create_task(
        provider.classify(classify_request("e1", run_id=job_id), model=SONNET, timeout_s=1)
    )
    await asyncio.sleep(0)  # the reservation is now queued behind the held transaction
    call.cancel()
    release.set()
    await holder

    with pytest.raises(asyncio.CancelledError):
        await call

    assert inner.calls == 0
    (row,) = await ledger(db)
    assert (row["outcome"], row["cost_usd"]) == ("cancelled", 0.0)


async def race_with_tasks(db, audit, settings, runs):
    """Two reservations overlap: the admitted call is still in flight when the other asks."""
    release = asyncio.Event()

    class Waiting(FakeProvider):
        async def classify(self, req, *, model, timeout_s):
            await release.wait()
            return await super().classify(req, model=model, timeout_s=timeout_s)

    inner = Waiting()
    provider = MeteredProvider(inner, db, audit, settings)
    calls = [
        asyncio.create_task(
            provider.classify(classify_request("e1", run_id=run), model=SONNET, timeout_s=1)
        )
        for run in runs
    ]
    done, _ = await asyncio.wait(calls, return_when=asyncio.FIRST_COMPLETED, timeout=5)
    release.set()
    results = await asyncio.gather(*calls, return_exceptions=True)
    assert len(done) == 1 and inner.calls == 1
    return ["day" if isinstance(r, BudgetExceeded) else "admitted" for r in results]


async def race_with_processes(db, env, runs):
    """Both processes ask while a third transaction holds the lock, then it is released."""
    context = multiprocessing.get_context("spawn")
    ready, results, go = context.Queue(), context.Queue(), context.Event()
    workers = [
        context.Process(target=reserve_in_child, args=(str(db.path), run, env, ready, go, results))
        for run in runs
    ]
    for worker in workers:
        worker.start()
    try:
        for _ in workers:
            await asyncio.to_thread(ready.get, True, 30)
        holder, release = await hold_write_lock(db)
        go.set()
        await asyncio.sleep(LOCK_HOLD_S)  # widens the race; correctness does not depend on it
        release.set()
        await holder
        return [await asyncio.to_thread(results.get, True, 30) for _ in workers]
    finally:
        for worker in workers:
            await asyncio.to_thread(worker.join, 30)
            worker.kill()


@pytest.mark.parametrize("contenders", ["tasks", "processes"])
async def test_concurrent_reservations_single_admission(db, audit, make_settings, contenders):
    runs = [await new_job(db, "c"), await new_job(db, "d")]
    env = {"GITHUB_WEBHOOK_SECRET": SECRET, "CPA_MAX_DAILY_COST_USD": ONE_CALL_CAP}

    if contenders == "tasks":
        settings = make_settings(CPA_MAX_DAILY_COST_USD=ONE_CALL_CAP)
        results = await race_with_tasks(db, audit, settings, runs)
    else:
        results = await race_with_processes(db, env, runs)

    assert sorted(results) == ["admitted", "day"]
    outcomes = sorted(row["outcome"] for row in await ledger(db))
    assert outcomes == sorted(["budget_exceeded", "ok" if contenders == "tasks" else "reserved"])
