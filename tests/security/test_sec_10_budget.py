"""SEC-10, provider share (WP-16): a budget of $0.01 stops a priced provider before it spends.

The degraded run (`BUDGET_EXCEEDED`) belongs to WP-11 and WP-18.
"""

import pytest

from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import BudgetExceeded, ModelPriceUnknown
from contextproof_agent.model.registry import MeteredProvider
from contextproof_agent.store.db import Database
from tests.helpers.builders import SECRET
from tests.unit.model.support import SONNET, classify_request, ledger, new_job

ATTEMPTS = 25


class PricedProvider:
    name = "anthropic"
    supports = frozenset({"classify", "verify"})
    calls = 0

    async def classify(self, req, *, model, timeout_s):
        self.calls += 1
        raise AssertionError("a call over budget must never reach the provider")


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "sec10.db")
    database.migrate()
    yield database
    database.close()


@pytest.mark.parametrize("cap", ["CPA_MAX_RUN_COST_USD", "CPA_MAX_DAILY_COST_USD"])
async def test_sec_10_repeated_calls_over_budget_never_reach_the_provider(db, cap):
    settings = load_settings({"GITHUB_WEBHOOK_SECRET": SECRET, cap: "0.01"})
    inner = PricedProvider()
    provider = MeteredProvider(inner, db, AuditLog(db), settings)
    request = classify_request("e1", run_id=await new_job(db))

    for _ in range(ATTEMPTS):
        with pytest.raises(BudgetExceeded):
            await provider.classify(request, model=SONNET, timeout_s=1)

    assert inner.calls == 0
    rows = await ledger(db)
    assert len(rows) == ATTEMPTS
    assert {(row["outcome"], row["cost_usd"]) for row in rows} == {("budget_exceeded", 0.0)}


async def test_sec_10_unpriced_model_never_reaches_the_provider(db):
    """ADR-024: a model without a price is never called, however large the caps are."""
    settings = load_settings({"GITHUB_WEBHOOK_SECRET": SECRET})
    inner = PricedProvider()
    provider = MeteredProvider(inner, db, AuditLog(db), settings)
    request = classify_request("e1", run_id=await new_job(db))

    for _ in range(ATTEMPTS):
        with pytest.raises(ModelPriceUnknown):
            await provider.classify(request, model="claude-unlisted", timeout_s=1)

    assert inner.calls == 0
    rows = await ledger(db)
    assert {(row["outcome"], row["cost_usd"]) for row in rows} == {("price_unknown", 0.0)}
    assert len(rows) == ATTEMPTS
