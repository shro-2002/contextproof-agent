import asyncio

import pytest

from contextproof_agent.domain.errors import (
    ModelOutputTruncated,
    ModelPermanentError,
    ModelRefusal,
    ModelRetryableError,
    ModelSchemaError,
)
from contextproof_agent.model.registry import MeteredProvider
from contextproof_agent.model.replay_provider import request_hash
from tests.unit.model.support import (
    HAIKU,
    SONNET,
    FakeProvider,
    classify_request,
    ledger,
    usage,
    verify_request,
)


async def test_unknown_model_call_costs_zero_and_is_audited(db, audit, make_settings, job_id):
    inner = FakeProvider(answer="claude-unknown", cost=0.0)
    provider = MeteredProvider(inner, db, audit, make_settings())

    await provider.classify(classify_request("e1", run_id=job_id), model=SONNET, timeout_s=1)

    (event,) = [e for e in audit.events if e.type == "model.price_unknown"]
    assert (event.actor, event.payload) == ("model", {"model": "claude-unknown"})
    assert (await ledger(db))[0]["cost_usd"] == 0.0


async def test_ok_call_records_the_answering_model_and_usage(db, audit, make_settings, job_id):
    provider = MeteredProvider(FakeProvider(answer=HAIKU), db, audit, make_settings())
    req = classify_request("e1", run_id=job_id)

    result = await provider.classify(req, model=SONNET, timeout_s=1)

    (row,) = await ledger(db)
    assert result.usage.model == HAIKU
    assert (row["outcome"], row["model"], row["provider"]) == ("ok", HAIKU, "anthropic")
    assert (row["input_tokens"], row["output_tokens"], row["cost_usd"]) == (100, 20, 0.003)
    assert row["request_hash"] == request_hash("classify", SONNET, req.payload)
    assert row["started_at"] and row["finished_at"]
    assert audit.events == []


async def test_verify_calls_are_guarded_and_recorded(db, audit, make_settings, job_id):
    provider = MeteredProvider(FakeProvider(answer=HAIKU), db, audit, make_settings())

    await provider.verify(verify_request("e1", run_id=job_id), model=HAIKU, timeout_s=1)

    assert [r["role"] for r in await ledger(db)] == ["verify"]
    assert (provider.name, provider.supports) == ("anthropic", FakeProvider.supports)


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (ModelRetryableError("429"), "retryable_error"),
        (TimeoutError(), "retryable_error"),
        (ModelPermanentError("401"), "permanent_error"),
        (RuntimeError("adapter bug"), "permanent_error"),
        (ModelRefusal("cyber"), "refusal"),
        (ModelOutputTruncated(), "truncated"),
        (ModelSchemaError("{}"), "schema_error"),
        (asyncio.CancelledError(), "cancelled"),
    ],
)
async def test_every_failed_call_inserts_one_row(db, audit, make_settings, job_id, error, outcome):
    provider = MeteredProvider(FakeProvider(error), db, audit, make_settings())

    with pytest.raises(type(error)) as caught:
        await provider.classify(classify_request("e1", run_id=job_id), model=SONNET, timeout_s=1)

    assert caught.value is error
    (row,) = await ledger(db)
    assert (row["outcome"], row["model"], row["cost_usd"]) == (outcome, SONNET, 0.0)


async def test_billed_usage_on_a_failed_call_is_counted(db, audit, make_settings, job_id):
    error = ModelOutputTruncated(usage=usage(SONNET, 0.16))
    provider = MeteredProvider(FakeProvider(error), db, audit, make_settings())

    with pytest.raises(ModelOutputTruncated):
        await provider.classify(classify_request("e1", run_id=job_id), model=SONNET, timeout_s=1)

    (row,) = await ledger(db)
    assert (row["outcome"], row["cost_usd"], row["output_tokens"]) == ("truncated", 0.16, 20)


async def test_cancelling_a_pending_call_records_cancelled(db, audit, make_settings, job_id):
    started = asyncio.Event()

    class Hanging(FakeProvider):
        async def classify(self, req, *, model, timeout_s):
            started.set()
            await asyncio.Event().wait()

    provider = MeteredProvider(Hanging(), db, audit, make_settings())
    req = classify_request("e1", run_id=job_id)
    task = asyncio.create_task(provider.classify(req, model=SONNET, timeout_s=1))
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert [r["outcome"] for r in await ledger(db)] == ["cancelled"]
