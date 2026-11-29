"""Ruling 2026-11-29 (MPI section 3 step 3): invalid usage becomes the estimate."""

import json

import pytest
from pydantic import ValidationError

from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import ModelOutputTruncated, ModelSchemaError
from contextproof_agent.domain.models import ClassifyStageOutput, ModelUsage
from contextproof_agent.model.provider import ClassifyOutput
from contextproof_agent.model.registry import MAX_OUTPUT_TOKENS, MeteredProvider
from contextproof_agent.model.usage import reported_usage
from contextproof_agent.runtime.wiring import build_runtime
from tests.helpers.builders import SECRET, make_snapshot, signed_headers, webhook_body
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider
from tests.integration.test_skeleton_e2e import post_webhook, run_until_terminal
from tests.unit.model.support import (
    SONNET,
    FakeProvider,
    classify_request,
    expected_estimate,
    ledger,
    usage,
)

NAN, INF = float("nan"), float("inf")
TOO_MANY = 2**63  # does not fit the ledger's integer column


def raw_usage(**changes) -> ModelUsage:
    """A usage record that skipped validation, as arithmetic or a careless adapter could."""
    return ModelUsage.model_construct(**(usage().model_dump() | changes))


class Reporting(FakeProvider):
    """Answers with whatever usage the test hands it."""

    def __init__(self, record: ModelUsage):
        super().__init__()
        self.record = record

    async def classify(self, req, *, model, timeout_s):
        result = await super().classify(req, model=model, timeout_s=timeout_s)
        return result.model_copy(update={"usage": self.record})


def invalid_events(audit) -> list[dict]:
    return [e.payload for e in audit.events if e.type == "model.usage_invalid"]


async def metered_call(db, audit, settings, job_id, inner):
    provider = MeteredProvider(inner, db, audit, settings)
    req = classify_request("e1", run_id=job_id)
    return req, await provider.classify(req, model=SONNET, timeout_s=1)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("input_tokens", -1), ("output_tokens", -5_000), ("input_tokens", NAN),
        ("output_tokens", INF), ("input_tokens", 1.5), ("output_tokens", TOO_MANY),
        ("cost_usd", -0.5), ("cost_usd", NAN), ("cost_usd", INF), ("cost_usd", -INF),
    ],
)  # fmt: skip
async def test_non_finite_usage_replaced_by_estimate(
    db, audit, make_settings, job_id, field, value
):
    inner = Reporting(raw_usage(**{field: value}))

    req, result = await metered_call(db, audit, make_settings(), job_id, inner)

    estimate = expected_estimate(req)
    estimated = {
        "input_tokens": len(req.payload.model_dump_json()) // 4,
        "output_tokens": MAX_OUTPUT_TOKENS,
        "cost_usd": estimate,
    }
    (row,) = await ledger(db)
    assert (row["outcome"], row["cost_usd"]) == ("ok", estimate)
    assert row[field] == estimated[field]
    assert getattr(result.usage, field) == estimated[field]
    assert result.usage.cost_usd == estimate
    assert ModelUsage.model_validate_json(result.usage.model_dump_json()) == result.usage
    assert invalid_events(audit) == [{"model": SONNET, "fields": [field]}]


async def test_valid_usage_is_left_alone(db, audit, make_settings, job_id):
    record = usage(cost=0.0).model_copy(update={"input_tokens": 0})

    _, result = await metered_call(db, audit, make_settings(), job_id, Reporting(record))

    assert result.usage == record
    assert invalid_events(audit) == []


async def test_higher_valid_cost_is_not_lowered_to_the_estimate(db, audit, make_settings, job_id):
    inner = Reporting(raw_usage(input_tokens=-1, cost_usd=0.4))

    _, result = await metered_call(db, audit, make_settings(), job_id, inner)

    assert result.usage.cost_usd == (await ledger(db))[0]["cost_usd"] == 0.4


async def test_billed_usage_on_a_failed_call_is_checked(db, audit, make_settings, job_id):
    error = ModelOutputTruncated(usage=raw_usage(cost_usd=NAN, output_tokens=-1))
    provider = MeteredProvider(FakeProvider(error), db, audit, make_settings())
    req = classify_request("e1", run_id=job_id)

    with pytest.raises(ModelOutputTruncated):
        await provider.classify(req, model=SONNET, timeout_s=1)

    (row,) = await ledger(db)
    assert (row["outcome"], row["cost_usd"]) == ("truncated", expected_estimate(req))
    assert row["output_tokens"] == MAX_OUTPUT_TOKENS
    assert invalid_events(audit) == [{"model": SONNET, "fields": ["output_tokens", "cost_usd"]}]


class Unbuildable(FakeProvider):
    """An adapter that builds the record straight from bad SDK values."""

    async def classify(self, req, *, model, timeout_s):
        self.calls += 1
        return ModelUsage(
            provider=self.name, model=model, input_tokens=1, output_tokens=1, cost_usd=NAN
        )


async def test_usage_that_cannot_be_built_becomes_a_schema_error(db, audit, make_settings, job_id):
    provider = MeteredProvider(Unbuildable(), db, audit, make_settings())
    req = classify_request("e1", run_id=job_id)

    with pytest.raises(ModelSchemaError) as caught:
        await provider.classify(req, model=SONNET, timeout_s=1)

    assert isinstance(caught.value.__cause__, ValidationError)
    (row,) = await ledger(db)
    assert (row["outcome"], row["cost_usd"]) == ("schema_error", expected_estimate(req))
    assert invalid_events(audit) == [{"model": SONNET, "fields": ["cost_usd"]}]


async def test_other_validation_errors_are_not_converted(db, audit, make_settings, job_id):
    class Broken(FakeProvider):
        async def classify(self, req, *, model, timeout_s):
            ClassifyOutput.model_validate({"verdicts": "no"})

    provider = MeteredProvider(Broken(), db, audit, make_settings())

    with pytest.raises(ValidationError):
        await provider.classify(classify_request("e1", run_id=job_id), model=SONNET, timeout_s=1)

    assert (await ledger(db))[0]["outcome"] == "permanent_error"
    assert invalid_events(audit) == []


@pytest.mark.parametrize(
    "bad", [NAN, INF, -INF, -1, None, "12", 10**400], ids=lambda value: str(value)[:8]
)
def test_reported_usage_never_raises_on_adapter_values(bad):
    record = reported_usage("anthropic", SONNET, bad, bad, bad)

    assert (record.input_tokens, record.output_tokens, record.cost_usd) == (-1, -1, -1.0)
    kept = reported_usage("anthropic", SONNET, 3, 4, 0.5)
    assert (kept.input_tokens, kept.output_tokens, kept.cost_usd) == (3, 4, 0.5)


@pytest.mark.parametrize("reported", [0.001, 0.4], ids=["below", "above-estimate"])
async def test_cost_arithmetic_overflow_is_replaced_by_the_estimate(
    db, audit, make_settings, job_id, reported
):
    settings = make_settings(CPA_EXTRA_MODEL_PRICES=json.dumps({"claude-huge": [1e300, 1e300]}))
    record = usage(model="claude-huge", cost=reported).model_copy(update={"input_tokens": 2**62})

    req, _ = await metered_call(db, audit, settings, job_id, Reporting(record))

    assert (await ledger(db))[0]["cost_usd"] == max(reported, expected_estimate(req))
    assert invalid_events(audit) == [{"model": "claude-huge", "fields": ["cost_usd"]}]


async def test_free_provider_invalid_usage_is_cleaned_and_costs_nothing(
    db, audit, make_settings, job_id
):
    class BadFixture(ScriptedProvider):
        def _usage(self, model):
            return raw_usage(provider=self.name, input_tokens=-7, cost_usd=-1.0)

    _, result = await metered_call(db, audit, make_settings(), job_id, BadFixture())

    (row,) = await ledger(db)
    assert row["cost_usd"] == result.usage.cost_usd == 0.0
    assert row["input_tokens"] == result.usage.input_tokens >= 0
    assert invalid_events(audit) == [{"model": SONNET, "fields": ["input_tokens", "cost_usd"]}]


class LivelyBad(ScriptedProvider):
    """A paid provider whose every usage record is garbage."""

    name = "anthropic"

    def __init__(self, build):
        super().__init__()
        self.build = build

    def _usage(self, model):
        return self.build(self.name, model, NAN, -3, INF)


@pytest.mark.parametrize(
    ("build", "degraded"),
    [
        (reported_usage, None),
        (
            lambda provider, model, i, o, cost: ModelUsage(
                provider=provider, model=model, input_tokens=i, output_tokens=o, cost_usd=cost
            ),
            "SCHEMA_INVALID",
        ),
    ],
    ids=["reported_usage", "unbuildable"],
)
async def test_non_finite_usage_leaves_a_reloadable_classify_checkpoint(tmp_path, build, degraded):
    settings = load_settings(
        {
            "GITHUB_WEBHOOK_SECRET": SECRET,
            "CPA_DB_PATH": str(tmp_path / "usage.db"),
            # Room for the one repeat of a schema error: each Sonnet attempt holds $0.32.
            "CPA_MAX_RUN_COST_USD": "1.0",
        }
    )
    runtime = build_runtime(settings, forge=FakeForge(make_snapshot()), provider=LivelyBad(build))
    body = webhook_body()
    response = await post_webhook(runtime, body, signed_headers(body))
    job_id = response.json()["data"]["job_id"]

    state = await run_until_terminal(runtime, job_id)
    output = await runtime.jobs.stage_output(job_id, "CLASSIFYING", ClassifyStageOutput)
    rows = await ledger(runtime.db)
    runtime.close()

    assert state == "DONE"
    assert output.degraded_reason == degraded
    assert all(u.cost_usd >= 0 and u.input_tokens >= 0 for u in output.usage)
    assert bool(output.usage) is (degraded is None)
    assert rows and all(row["cost_usd"] > 0 and row["input_tokens"] >= 0 for row in rows)
