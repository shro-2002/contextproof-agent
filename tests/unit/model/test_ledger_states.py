"""ADR-025 ledger states: reserved, dispatched, settled, released, legacy."""

import asyncio
import sqlite3

import pytest

from contextproof_agent.audit.log import AuditLog
from contextproof_agent.domain.errors import (
    ActionCancelled,
    BudgetExceeded,
    KillSwitchEngaged,
    ModelPermanentError,
    ModelRetryableError,
)
from contextproof_agent.model import pricing
from contextproof_agent.model.dispatch import mark_dispatched, reserve_retry
from contextproof_agent.model.ledger import prepare_ledger
from contextproof_agent.model.pricing import estimate_usd, price_for
from contextproof_agent.model.registry import MAX_OUTPUT_TOKENS, MeteredProvider
from contextproof_agent.store.db import Database
from tests.helpers.legacy_db import OLD_COLUMNS, make_legacy_db
from tests.unit.model.support import (
    HAIKU,
    OPUS,
    SONNET,
    FakeProvider,
    classify_request,
    expected_estimate,
    ledger,
    seed_call,
    usage,
)


class Adapter(FakeProvider):
    """Marks dispatch itself, as the real adapter does, and fails where the test says."""

    marks_dispatch = True

    def __init__(self, *, before=None, after=None, **kwargs):
        super().__init__(**kwargs)
        self.before, self.after = before, after

    async def classify(self, req, *, model, timeout_s):
        if self.before:
            raise self.before
        await mark_dispatched()
        if self.after:
            raise self.after
        return await super().classify(req, model=model, timeout_s=timeout_s)


async def call(db, audit, settings, job_id, inner, model=SONNET):
    provider = MeteredProvider(inner, db, audit, settings)
    req = classify_request("e1", run_id=job_id)
    return req, await provider.classify(req, model=model, timeout_s=1)


def events(audit, kind: str) -> list[dict]:
    return [event.payload for event in audit.events if event.type == kind]


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (asyncio.CancelledError(), "cancelled"),
        (KillSwitchEngaged(), "cancelled"),
        (ActionCancelled("model", 1), "cancelled"),
        (ModelPermanentError("bad request body"), "permanent_error"),
        (ModelRetryableError("never sent"), "permanent_error"),
        (RuntimeError("adapter bug"), "permanent_error"),
    ],
)
async def test_reservation_released_only_when_not_dispatched(
    db, audit, make_settings, job_id, error, outcome
):
    with pytest.raises(type(error)):
        await call(db, audit, make_settings(), job_id, Adapter(before=error))

    (row,) = await ledger(db)
    assert (row["dispatched"], row["cost_usd"], row["outcome"]) == (0, 0.0, outcome)
    assert row["finished_at"]


async def test_startup_releases_only_undispatched_reservations(db, audit, make_settings, job_id):
    for number, dispatched in enumerate((0, 1, None)):
        await seed_call(
            db, job_id, 0.1, outcome="reserved", dispatched=dispatched,
            started_at=f"2026-11-28T08:0{number}:00Z",
        )  # fmt: skip

    assert prepare_ledger(db, audit, make_settings()) == 2

    released, kept, legacy = await ledger(db)
    assert (released["outcome"], released["cost_usd"]) == ("cancelled", 0.0)
    assert (kept["outcome"], kept["cost_usd"]) == ("permanent_error", 0.1)
    assert (legacy["outcome"], legacy["cost_usd"], legacy["finished_at"]) == ("reserved", 0.1, None)


@pytest.mark.parametrize(
    "error",
    [ModelRetryableError("529"), TimeoutError(), asyncio.CancelledError(), KillSwitchEngaged()],
    ids=["server-error", "timeout", "cancelled", "kill"],
)
async def test_dispatched_without_usage_keeps_estimate(db, audit, make_settings, job_id, error):
    settings = make_settings()
    with pytest.raises(type(error)):
        await call(db, audit, settings, job_id, Adapter(after=error))
    prepare_ledger(db, audit, settings)

    (row,) = await ledger(db)
    req = classify_request("e1", run_id=job_id)
    assert (row["dispatched"], row["cost_usd"]) == (1, expected_estimate(req))


async def test_provider_that_does_not_mark_is_treated_as_dispatched(
    db, audit, make_settings, job_id
):
    """Fail closed: an adapter that never calls `mark_dispatched` cannot release a hold."""
    inner = FakeProvider(ModelRetryableError("529"))

    with pytest.raises(ModelRetryableError):
        await call(db, audit, make_settings(), job_id, inner)

    (row,) = await ledger(db)
    assert row["dispatched"] == 1 and row["cost_usd"] > 0


async def test_dispatch_is_committed_before_the_provider_continues(
    db, audit, make_settings, job_id
):
    seen = []

    class Observing(Adapter):
        async def classify(self, req, *, model, timeout_s):
            seen.append([row["dispatched"] for row in await ledger(db)])
            await mark_dispatched()
            seen.append([row["dispatched"] for row in await ledger(db)])
            return await FakeProvider.classify(self, req, model=model, timeout_s=timeout_s)

    await call(db, audit, make_settings(), job_id, Observing())

    assert seen == [[0], [1]]
    assert [row["dispatched"] for row in await ledger(db)] == [1]


async def test_released_reservation_cannot_be_dispatched(db, audit, make_settings, job_id):
    """Another startup released it, so sending now would spend outside the caps."""
    settings = make_settings()
    sent = []

    class Late(Adapter):
        async def classify(self, req, *, model, timeout_s):
            prepare_ledger(db, audit, settings)
            await mark_dispatched()
            sent.append(req)

    with pytest.raises(ModelPermanentError):
        await call(db, audit, settings, job_id, Late())

    assert sent == []
    (row,) = await ledger(db)
    assert (row["dispatched"], row["cost_usd"]) == (0, 0.0)


async def test_mark_and_retry_outside_a_metered_call_do_nothing():
    await mark_dispatched()
    await reserve_retry(HAIKU, usage())


async def test_free_calls_are_recorded_as_not_dispatched(db, audit, make_settings, job_id):
    class Free(Adapter):
        name = "scripted"

        async def classify(self, req, *, model, timeout_s):
            await mark_dispatched()
            await reserve_retry(HAIKU, usage())
            return await FakeProvider.classify(self, req, model=model, timeout_s=timeout_s)

    await call(db, audit, make_settings(), job_id, Free(cost=0.0))

    assert [(r["dispatched"], r["cost_usd"]) for r in await ledger(db)] == [(0, 0.0)]


async def test_legacy_rows_not_rewritten(tmp_path, make_settings):
    path = tmp_path / "legacy.db"
    make_legacy_db(path)
    query = f"SELECT {OLD_COLUMNS} FROM model_calls ORDER BY call_id"
    before = sqlite3.connect(path).execute(query).fetchall()
    database = Database(path)
    database.migrate()

    assert prepare_ledger(database, AuditLog(database), make_settings()) == 0

    rows = await ledger(database)
    database.close()
    assert sqlite3.connect(path).execute(query).fetchall() == before
    assert {row["dispatched"] for row in rows} == {None}


class Refusing(Adapter):
    """First attempt is refused; the retry on the other model answers."""

    def __init__(self, first, **kwargs):
        super().__init__(**kwargs)
        self.first = first

    async def classify(self, req, *, model, timeout_s):
        await mark_dispatched()
        await reserve_retry(HAIKU, self.first)
        await mark_dispatched()
        return await FakeProvider.classify(self, req, model=HAIKU, timeout_s=timeout_s)


async def test_refusal_retry_reserves_separately(db, audit, make_settings, job_id):
    first = usage(SONNET, 0.02)
    inner = Refusing(first, answer=HAIKU, cost=0.001)

    _, result = await call(db, audit, make_settings(), job_id, inner)

    refused, answered = await ledger(db)
    assert (refused["model"], refused["outcome"], refused["cost_usd"]) == (SONNET, "refusal", 0.02)
    assert (answered["model"], answered["outcome"], answered["cost_usd"]) == (HAIKU, "ok", 0.001)
    assert refused["call_id"] != answered["call_id"]
    # Both rows keep the original request hash (R2-07).
    assert refused["request_hash"] == answered["request_hash"]
    assert [refused["dispatched"], answered["dispatched"]] == [1, 1]
    assert result.usage.cost_usd == 0.001


async def test_refusal_retry_over_budget_is_never_sent(db, audit, make_settings, job_id):
    """The first attempt stays settled; the retry has its own cap check."""
    settings = make_settings(CPA_MAX_RUN_COST_USD="0.33")
    inner = Refusing(usage(SONNET, 0.33))

    with pytest.raises(BudgetExceeded):
        await call(db, audit, settings, job_id, inner)

    refused, blocked = await ledger(db)
    assert (refused["outcome"], refused["cost_usd"]) == ("refusal", 0.33)
    assert (blocked["outcome"], blocked["cost_usd"], blocked["model"]) == (
        "budget_exceeded", 0.0, HAIKU,
    )  # fmt: skip
    assert inner.calls == 0


async def test_failed_retry_keeps_its_own_estimate(db, audit, make_settings, job_id):
    class FailingRetry(Refusing):
        async def classify(self, req, *, model, timeout_s):
            await mark_dispatched()
            await reserve_retry(HAIKU, self.first)
            await mark_dispatched()
            raise ModelRetryableError("529")

    with pytest.raises(ModelRetryableError):
        await call(db, audit, make_settings(), job_id, FailingRetry(usage(SONNET, 0.02)))

    refused, failed = await ledger(db)
    req = classify_request("e1", run_id=job_id)
    assert refused["cost_usd"] == 0.02
    assert (failed["outcome"], failed["cost_usd"]) == (
        "retryable_error", expected_estimate(req, HAIKU),
    )  # fmt: skip


@pytest.mark.parametrize(
    ("targets", "dearest"), [({SONNET}, SONNET), ({SONNET, OPUS}, OPUS)], ids=["same", "dearer"]
)
async def test_fallback_reservation_covers_two_attempts(
    db, audit, make_settings, job_id, monkeypatch, targets, dearest
):
    monkeypatch.setattr(pricing, "SERVER_FALLBACK_MODELS", frozenset(targets))
    settings = make_settings(CPA_MAX_RUN_COST_USD="5")
    inner = Adapter(after=ModelRetryableError("529"))

    with pytest.raises(ModelRetryableError):
        await call(db, audit, settings, job_id, inner)

    chars = len(classify_request("e1").payload.model_dump_json())
    one_attempt = estimate_usd(price_for(dearest), chars, MAX_OUTPUT_TOKENS)
    assert (await ledger(db))[0]["cost_usd"] == pytest.approx(2 * one_attempt)


async def test_model_without_fallback_reserves_one_attempt(db, audit, make_settings, job_id):
    with pytest.raises(ModelRetryableError):
        await call(
            db, audit, make_settings(), job_id,
            Adapter(after=ModelRetryableError("529")), model=HAIKU,
        )  # fmt: skip

    chars = len(classify_request("e1").payload.model_dump_json())
    expected = estimate_usd(price_for(HAIKU), chars, MAX_OUTPUT_TOKENS)
    assert (await ledger(db))[0]["cost_usd"] == pytest.approx(expected)


async def test_settlement_over_the_reservation_is_recorded_and_audited(
    db, audit, make_settings, job_id
):
    req, _ = await call(db, audit, make_settings(), job_id, Adapter(cost=0.75))

    (row,) = await ledger(db)
    assert row["cost_usd"] == 0.75
    assert events(audit, "model.settle_over_reservation") == [
        {
            "role": "classify",
            "request_hash": row["request_hash"],
            "reserved_usd": expected_estimate(req),
            "settled_usd": 0.75,
        }
    ]


async def test_settlement_within_the_reservation_is_not_audited(db, audit, make_settings, job_id):
    await call(db, audit, make_settings(), job_id, Adapter())

    assert events(audit, "model.settle_over_reservation") == []
