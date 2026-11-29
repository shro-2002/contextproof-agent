"""ADR-024: fail-closed, reserving budget admission (WP-16 AC10-AC13)."""

import json
import sqlite3

import pytest

from contextproof_agent.cli import main
from contextproof_agent.domain.errors import (
    BudgetExceeded,
    KillSwitchEngaged,
    ModelPriceUnknown,
)
from contextproof_agent.model.registry import MeteredProvider
from contextproof_agent.model.replay_provider import (
    ReplayProvider,
    request_hash,
    write_replay_fixture,
)
from tests.helpers.builders import SECRET
from tests.helpers.scripted_provider import ScriptedProvider
from tests.unit.model.support import (
    SONNET,
    FakeProvider,
    classify_request,
    classify_result,
    expected_estimate,
    ledger,
    new_job,
    seed_call,
    verify_request,
)

UNKNOWN = "claude-unlisted"
EXTRA = json.dumps({UNKNOWN: [1.0, 2.0]})


@pytest.mark.parametrize(
    ("role", "request_for"), [("classify", classify_request), ("verify", verify_request)]
)
async def test_unknown_model_fails_closed_before_dispatch(
    db, audit, make_settings, job_id, role, request_for
):
    inner = FakeProvider()
    settings = make_settings(CPA_MAX_RUN_COST_USD="1000", CPA_MAX_DAILY_COST_USD="1000")
    provider = MeteredProvider(inner, db, audit, settings)

    with pytest.raises(ModelPriceUnknown) as caught:
        await getattr(provider, role)(request_for("e1", run_id=job_id), model=UNKNOWN, timeout_s=1)

    assert isinstance(caught.value, BudgetExceeded)  # the run degrades BUDGET_EXCEEDED
    assert caught.value.model == UNKNOWN
    assert inner.calls == 0
    (row,) = await ledger(db)
    assert (row["outcome"], row["cost_usd"], row["model"]) == ("price_unknown", 0.0, UNKNOWN)
    assert [(e.type, e.payload) for e in audit.events] == [
        ("model.price_unknown", {"model": UNKNOWN})
    ]
    with pytest.raises(ModelPriceUnknown):
        await provider.guard.check(job_id, 0, 1, UNKNOWN)


async def test_extra_model_price_admits_and_charges(db, audit, make_settings, job_id):
    inner = FakeProvider(answer=UNKNOWN, cost=0.0)
    provider = MeteredProvider(inner, db, audit, make_settings(CPA_EXTRA_MODEL_PRICES=EXTRA))

    await provider.classify(classify_request("e1", run_id=job_id), model=UNKNOWN, timeout_s=1)

    (row,) = await ledger(db)
    assert inner.calls == 1
    # 100 input tokens x $1 + 20 output tokens x $2, per million.
    assert (row["outcome"], row["cost_usd"]) == ("ok", pytest.approx(0.00014))
    assert audit.events == []


@pytest.mark.parametrize(
    "value",
    ["not json", '{"m": [0, 1]}', '{"m": [1, -2]}', '{"m": [1]}', '{"": [1, 1]}', "[1, 2]"],
)
def test_invalid_extra_price_exit_78(tmp_path, monkeypatch, capsys, value):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("CPA_EXTRA_MODEL_PRICES", value)

    assert main(["spend"]) == 78

    assert "CPA_EXTRA_MODEL_PRICES" in capsys.readouterr().err


class Observing(FakeProvider):
    """Reads the ledger from inside the provider call."""

    def __init__(self, db, **kwargs):
        super().__init__(**kwargs)
        self.db, self.during = db, []

    async def classify(self, req, *, model, timeout_s):
        self.during = await ledger(self.db)
        return await super().classify(req, model=model, timeout_s=timeout_s)


async def test_reservation_written_and_settled(db, audit, make_settings, job_id):
    inner = Observing(db)
    provider = MeteredProvider(inner, db, audit, make_settings())
    req = classify_request("e1", run_id=job_id)

    await provider.classify(req, model=SONNET, timeout_s=1)

    (held,) = inner.during
    assert (held["outcome"], held["cost_usd"]) == ("reserved", expected_estimate(req))
    assert held["dispatched"] == 1  # this provider does not mark, so the meter did
    assert held["finished_at"] is None
    (settled,) = await ledger(db)
    assert settled["call_id"] == held["call_id"]
    assert (settled["outcome"], settled["cost_usd"]) == ("ok", 0.003)
    assert settled["finished_at"]


async def test_call_refused_before_dispatch_settles_to_zero(db, audit, make_settings, job_id):
    inner = FakeProvider(KillSwitchEngaged())
    inner.marks_dispatch = True  # refused before it ever marked the call as sent
    provider = MeteredProvider(inner, db, audit, make_settings())

    with pytest.raises(KillSwitchEngaged):
        await provider.classify(classify_request("e1", run_id=job_id), model=SONNET, timeout_s=1)

    (row,) = await ledger(db)
    assert (row["outcome"], row["cost_usd"]) == ("cancelled", 0.0)


async def test_call_for_an_unknown_run_is_never_dispatched(db, audit, make_settings):
    inner = FakeProvider()
    provider = MeteredProvider(inner, db, audit, make_settings())
    req = classify_request("e1", run_id="run_missing")

    with pytest.raises(sqlite3.IntegrityError):
        await provider.classify(req, model=SONNET, timeout_s=1)

    assert inner.calls == 0


@pytest.mark.parametrize(
    ("input_tokens", "answered_at_requested_price"), [(100, False), (1_000_000, True)]
)
async def test_unpriced_fallback_never_zero_cost(
    db, audit, make_settings, job_id, input_tokens, answered_at_requested_price
):
    class Fallback(FakeProvider):
        async def classify(self, req, *, model, timeout_s):
            result = await super().classify(req, model=model, timeout_s=timeout_s)
            billed = result.usage.model_copy(update={"input_tokens": input_tokens})
            return result.model_copy(update={"usage": billed})

    provider = MeteredProvider(Fallback(answer=UNKNOWN, cost=0.0), db, audit, make_settings())
    req = classify_request("e1", run_id=job_id)

    await provider.classify(req, model=SONNET, timeout_s=1)

    (row,) = await ledger(db)
    # The configured Sonnet price for the reported tokens, or the estimate if that is higher.
    requested = (input_tokens * 2.0 + 20 * 10.0) / 1_000_000
    assert row["model"] == UNKNOWN
    assert row["cost_usd"] == pytest.approx(max(requested, expected_estimate(req)))
    assert (row["cost_usd"] > expected_estimate(req)) is answered_at_requested_price
    unknown = [("model.price_unknown", {"model": UNKNOWN})]
    over = ["model.settle_over_reservation"] if answered_at_requested_price else []
    assert [(e.type, e.payload) for e in audit.events][:1] == unknown
    assert [e.type for e in audit.events][1:] == over


@pytest.mark.parametrize("tokens", [0, -5_000])
async def test_dispatched_paid_call_never_records_zero(db, audit, make_settings, job_id, tokens):
    class NoUsage(FakeProvider):
        async def classify(self, req, *, model, timeout_s):
            result = await super().classify(req, model=model, timeout_s=timeout_s)
            empty = result.usage.model_copy(
                update={"input_tokens": tokens, "output_tokens": tokens, "cost_usd": 0.0}
            )
            return result.model_copy(update={"usage": empty})

    provider = MeteredProvider(NoUsage(), db, audit, make_settings())
    req = classify_request("e1", run_id=job_id)

    await provider.classify(req, model=SONNET, timeout_s=1)

    assert (await ledger(db))[0]["cost_usd"] == expected_estimate(req)


async def test_replay_skips_admission(db, audit, make_settings, job_id, tmp_path):
    other = await new_job(db, "c")
    await seed_call(db, other, 100.0)  # far over both caps
    req = classify_request("e1", run_id=job_id)
    req_hash = request_hash("classify", UNKNOWN, req.payload)
    write_replay_fixture(
        "classify", req_hash, req.payload.model_dump(mode="json"),
        classify_result("e1", req_hash=req_hash), tmp_path, recorded_model=UNKNOWN,
    )  # fmt: skip
    provider = MeteredProvider(ReplayProvider(tmp_path), db, audit, make_settings())

    result = await provider.classify(req, model=UNKNOWN, timeout_s=1)

    assert result.usage.cost_usd == 0.0
    row = (await ledger(db))[-1]
    assert (row["outcome"], row["cost_usd"], row["provider"]) == ("ok", 0.0, "replay")
    assert audit.events == []


async def test_scripted_provider_skips_admission_and_is_recorded(db, audit, make_settings, job_id):
    await seed_call(db, await new_job(db, "c"), 100.0)
    provider = MeteredProvider(ScriptedProvider(), db, audit, make_settings())

    await provider.classify(classify_request("e1", run_id=job_id), model=UNKNOWN, timeout_s=1)

    row = (await ledger(db))[-1]
    assert (row["outcome"], row["cost_usd"], row["provider"]) == ("ok", 0.0, "scripted")
