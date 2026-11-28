import logging

import pytest

from contextproof_agent.domain.errors import (
    BudgetExceeded,
    ConfigError,
)
from contextproof_agent.model import registry
from contextproof_agent.model.pricing import PRICE_TABLE, cost_usd, estimate_usd, is_priced
from contextproof_agent.model.registry import (
    MAX_OUTPUT_TOKENS,
    SERVER_FALLBACK_MODELS,
    BudgetGuard,
    MeteredProvider,
    get_provider,
)
from contextproof_agent.model.replay_provider import ReplayProvider
from tests.unit.model.support import (
    HAIKU,
    SONNET,
    FakeProvider,
    classify_request,
    ledger,
    new_job,
    verify_request,
)

OPUS = "claude-opus-5-5"
OUTPUT_TOKENS_FOR_TWO_CENTS = 2_000  # Sonnet: 2,000 x $10 per million = $0.02
MILLION = 1_000_000


async def seed_spend(db, job_id, cost, started_at="2026-11-28T08:00:00Z"):
    await db.write(
        lambda c: c.execute(
            "INSERT INTO model_calls (call_id, job_id, role, provider, model, request_hash,"
            " cost_usd, outcome, started_at) VALUES (?, ?, 'classify', 'anthropic', ?, 'h',"
            " ?, 'ok', ?)",
            (f"call-{job_id}-{started_at}-{cost}", job_id, SONNET, cost, started_at),
        )
    )


@pytest.mark.parametrize(
    ("model", "expected"), [(SONNET, 2.0 + 10.0), (HAIKU, 0.1 + 0.5), (OPUS, 4.0 + 20.0)]
)
def test_price_table_costs(model, expected):
    assert cost_usd(model, MILLION, MILLION) == pytest.approx(expected)
    assert cost_usd(model, 0, 0) == 0.0


def test_price_table_is_exactly_the_documented_models():
    assert set(PRICE_TABLE) == {SONNET, HAIKU, OPUS}


def test_unknown_model_price_conservative_estimate():
    assert not is_priced("claude-unknown")
    assert cost_usd("claude-unknown", MILLION, MILLION) == 0.0
    assert estimate_usd("claude-unknown", 4_000, 1_000) == estimate_usd(OPUS, 4_000, 1_000)
    # (4,000 chars / 4) x $4 + 1,000 x $20, per million.
    assert estimate_usd(OPUS, 4_000, 1_000) == pytest.approx(0.024)


@pytest.mark.parametrize(
    ("scope", "env", "earlier_spend", "limit"),
    [("run", {"CPA_MAX_RUN_COST_USD": "0.01"}, 0.0, 0.01), ("day", {}, 4.99, 5.0)],
)
async def test_budget_run_and_day_caps_block_call(
    db, audit, make_settings, job_id, scope, env, earlier_spend, limit
):
    """AC5. The day's earlier spend belongs to another run, so only the day cap sees it."""
    await seed_spend(db, await new_job(db, "c"), earlier_spend)
    inner = FakeProvider()
    provider = MeteredProvider(inner, db, audit, make_settings(**env))

    with pytest.raises(BudgetExceeded) as caught:
        await provider.classify(classify_request("e1", run_id=job_id), model=SONNET, timeout_s=1)

    assert caught.value.context["scope"] == scope
    assert inner.calls == 0
    blocked = (await ledger(db))[-1]
    assert (blocked["job_id"], blocked["outcome"], blocked["cost_usd"]) == (
        job_id, "budget_exceeded", 0.0,
    )  # fmt: skip
    (event,) = audit.events
    assert (event.type, event.actor, event.run_id) == ("budget.exceeded", "system", job_id)
    assert event.payload == {"scope": scope, "spent": earlier_spend, "limit": limit}


async def test_guard_allows_a_call_exactly_at_the_cap(db, audit, make_settings, job_id):
    estimate = estimate_usd(SONNET, 0, OUTPUT_TOKENS_FOR_TWO_CENTS)
    guard = BudgetGuard(db, audit, make_settings(CPA_MAX_RUN_COST_USD=str(estimate)))

    await guard.check(job_id, 0, OUTPUT_TOKENS_FOR_TWO_CENTS, SONNET)
    await seed_spend(db, job_id, 0.000001)

    with pytest.raises(BudgetExceeded):
        await guard.check(job_id, 0, OUTPUT_TOKENS_FOR_TWO_CENTS, SONNET)


async def test_run_spend_is_per_run(db, audit, make_settings, job_id):
    other = await new_job(db, "c")
    await seed_spend(db, other, 0.49)
    guard = BudgetGuard(db, audit, make_settings())

    await guard.check(job_id, 0, MAX_OUTPUT_TOKENS, SONNET)

    with pytest.raises(BudgetExceeded) as caught:
        await guard.check(other, 0, MAX_OUTPUT_TOKENS, SONNET)
    assert caught.value.context["scope"] == "run"


async def test_unknown_model_cannot_slip_under_the_cap(db, audit, make_settings, job_id):
    guard = BudgetGuard(db, audit, make_settings(CPA_MAX_RUN_COST_USD="0.20"))

    await guard.check(job_id, 0, MAX_OUTPUT_TOKENS, SONNET)  # $0.16

    with pytest.raises(BudgetExceeded):
        await guard.check(job_id, 0, MAX_OUTPUT_TOKENS, "claude-unknown")  # $0.32


async def test_prompt_size_counts_towards_the_estimate(db, audit, make_settings, job_id):
    guard = BudgetGuard(db, audit, make_settings(CPA_MAX_RUN_COST_USD="0.20"))

    with pytest.raises(BudgetExceeded):
        await guard.check(job_id, 100_000, MAX_OUTPUT_TOKENS, SONNET)  # $0.16 + $0.05


async def test_day_boundary_uses_utc_date(db, audit, make_settings, job_id, clock):
    other = await new_job(db, "c")
    await seed_spend(db, other, 5.0, started_at="2026-11-27T23:59:59Z")
    guard = BudgetGuard(db, audit, make_settings())

    await guard.check(job_id, 0, MAX_OUTPUT_TOKENS, SONNET)  # yesterday does not count

    await seed_spend(db, other, 5.0, started_at="2026-11-28T00:00:00Z")
    with pytest.raises(BudgetExceeded):
        await guard.check(job_id, 0, MAX_OUTPUT_TOKENS, SONNET)

    clock.advance(24 * 3600)
    await guard.check(job_id, 0, MAX_OUTPUT_TOKENS, SONNET)


def test_get_provider_returns_replay_and_the_configured_model(make_settings, tmp_path):
    settings = make_settings(CPA_VERIFIER_MODEL=OPUS)

    classifier, model = get_provider("classify", settings)

    assert isinstance(classifier, ReplayProvider)
    assert classifier.directory == tmp_path / "replay"
    assert model == SONNET
    assert get_provider("verify", settings)[1] == OPUS


def test_get_provider_rejects_an_unsupported_role(make_settings, monkeypatch):
    monkeypatch.setattr(ReplayProvider, "supports", frozenset({"classify"}))

    with pytest.raises(ConfigError) as caught:
        get_provider("verify", make_settings())

    assert caught.value.variable == "CPA_VERIFIER_PROVIDER"


def test_get_provider_reports_a_missing_adapter_as_config_error(make_settings, monkeypatch):
    monkeypatch.setitem(registry.PROVIDERS, "anthropic", "contextproof_agent.model.absent:Provider")
    settings = make_settings(CPA_CLASSIFIER_PROVIDER="anthropic", ANTHROPIC_API_KEY="k" * 20)

    with pytest.raises(ConfigError) as caught:
        get_provider("classify", settings)

    assert caught.value.variable == "CPA_CLASSIFIER_PROVIDER"


def test_broken_dependency_inside_an_adapter_is_not_hidden(make_settings, monkeypatch, tmp_path):
    (tmp_path / "broken_adapter.py").write_text("import not_installed_anywhere\n")
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.setitem(registry.PROVIDERS, "replay", "broken_adapter:Provider")

    with pytest.raises(ModuleNotFoundError):
        get_provider("classify", make_settings())


def test_replay_in_github_mode_warns(make_settings, caplog):
    settings = make_settings(
        CPA_MODE="github", GITHUB_TOKEN="t" * 20, CPA_REPO_ALLOWLIST="owner/repo"
    )

    with caplog.at_level(logging.WARNING):
        get_provider("classify", settings)

    assert "replay" in caplog.text


@pytest.mark.parametrize(
    ("role", "request_for"), [("classify", classify_request), ("verify", verify_request)]
)
async def test_live_provider_from_the_factory_fails_closed_unless_metered(
    db, audit, make_settings, job_id, monkeypatch, role, request_for
):
    """Wiring that forgets `MeteredProvider` must fail loudly, not spend without a cap."""
    monkeypatch.setitem(registry.PROVIDERS, "anthropic", "tests.unit.model.support:FakeProvider")
    settings = make_settings(
        CPA_CLASSIFIER_PROVIDER="anthropic", CPA_VERIFIER_PROVIDER="anthropic",
        ANTHROPIC_API_KEY="k" * 20,
    )  # fmt: skip
    provider, model = get_provider(role, settings)
    req = request_for("e1", run_id=job_id)

    with pytest.raises(ConfigError):
        await getattr(provider, role)(req, model=model, timeout_s=1)
    assert await ledger(db) == []

    metered = MeteredProvider(provider, db, audit, settings)
    await getattr(metered, role)(req, model=model, timeout_s=1)

    assert (metered.name, metered.supports) == ("anthropic", FakeProvider.supports)
    assert [r["outcome"] for r in await ledger(db)] == ["ok"]


def test_server_fallback_membership_is_by_model():
    assert SONNET in SERVER_FALLBACK_MODELS
    assert HAIKU not in SERVER_FALLBACK_MODELS
