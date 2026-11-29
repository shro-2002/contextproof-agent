"""ADR-024: reservations left by a crash are settled at startup, wired by the composition root."""

import pytest

from contextproof_agent.config import load_settings
from contextproof_agent.model.ledger import prepare_ledger
from contextproof_agent.model.registry import MeteredProvider
from contextproof_agent.runtime.wiring import build_runtime
from tests.helpers.builders import SECRET, make_snapshot
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider
from tests.unit.model.support import (
    SONNET,
    FakeProvider,
    classify_request,
    ledger,
    new_job,
    seed_call,
)


async def test_reserved_row_at_startup_settles_to_its_estimate(db, audit, make_settings, job_id):
    await seed_call(db, job_id, 0.16, outcome="reserved", dispatched=1)
    await seed_call(db, job_id, 0.05, outcome="ok", started_at="2026-11-28T08:30:00Z")

    assert prepare_ledger(db, audit, make_settings()) == 1

    stale, finished = await ledger(db)
    assert (stale["outcome"], stale["cost_usd"]) == ("permanent_error", 0.16)
    assert stale["finished_at"]
    assert (finished["outcome"], finished["cost_usd"]) == ("ok", 0.05)
    assert prepare_ledger(db, audit, make_settings()) == 0


async def test_owner_prices_are_audited_at_startup(db, audit, make_settings):
    settings = make_settings(CPA_EXTRA_MODEL_PRICES='{"claude-extra": [1, 2.5]}')

    prepare_ledger(db, audit, settings)

    assert [(e.actor, e.type, e.payload) for e in audit.events] == [
        (
            "system",
            "model.price_configured",
            {"model": "claude-extra", "input_usd_per_mtok": 1.0, "output_usd_per_mtok": 2.5},
        )
    ]


async def test_live_call_relabelled_by_another_startup_still_settles(
    db, audit, make_settings, job_id
):
    """A second process starting mid-call must not freeze the first process's cost.

    The provider here does not mark dispatch, so the meter marked it before sending.
    """
    settings = make_settings()

    class RestartedElsewhere(FakeProvider):
        async def classify(self, req, *, model, timeout_s):
            assert prepare_ledger(db, audit, settings) == 1
            return await super().classify(req, model=model, timeout_s=timeout_s)

    provider = MeteredProvider(RestartedElsewhere(), db, audit, settings)

    await provider.classify(classify_request("e1", run_id=job_id), model=SONNET, timeout_s=1)

    (row,) = await ledger(db)
    assert (row["outcome"], row["cost_usd"]) == ("ok", 0.003)


@pytest.fixture
def settings(tmp_path):
    return load_settings(
        {"GITHUB_WEBHOOK_SECRET": SECRET, "CPA_DB_PATH": str(tmp_path / "wired.db")}
    )


async def test_build_runtime_settles_stale_reservations_and_meters_both_roles(settings):
    first = build_runtime(settings, forge=FakeForge(make_snapshot()), provider=ScriptedProvider())
    job = await new_job(first.db)
    await seed_call(first.db, job, 0.16, outcome="reserved", dispatched=1)
    first.close()

    second = build_runtime(settings, forge=FakeForge(make_snapshot()), provider=ScriptedProvider())

    assert [row["outcome"] for row in await ledger(second.db)] == ["permanent_error"]
    ctx = second.worker._context_for(await second.jobs.get(job))
    assert isinstance(ctx.classifier, MeteredProvider)
    assert isinstance(ctx.verifier, MeteredProvider)
    second.close()
