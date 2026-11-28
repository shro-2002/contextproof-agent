"""Shared contract changes from ADR-024 (INTEGRATION_RULINGS section 2)."""

import json
import sqlite3

import pytest

from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import BudgetExceeded, ConfigError, ModelPriceUnknown
from contextproof_agent.domain.models import ClassifyStageOutput, ExtractOutput, PolicyRule
from contextproof_agent.policy.guard import guard_findings
from contextproof_agent.policy.registry import dangling_rules, incomplete_rules
from contextproof_agent.runtime.wiring import build_runtime
from contextproof_agent.store.db import Database
from tests.helpers.builders import SECRET, make_snapshot, make_trigger
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider

BASE = {"GITHUB_WEBHOOK_SECRET": SECRET}
RULE = PolicyRule(id="SEC-1", file="AGENTS.md", match="auth", anchor=None, description="d")


def prices(value):
    return load_settings(BASE | {"CPA_EXTRA_MODEL_PRICES": value}).extra_model_prices


def test_new_model_fields_default_empty():
    assert make_snapshot().oversized_files == ()
    fields = ExtractOutput.model_fields
    assert fields["incomplete_files"].default == fields["incomplete_rule_ids"].default == ()


def test_classify_output_unclassified_defaults_empty_and_round_trips():
    empty = ClassifyStageOutput(verdicts=(), usage=(), degraded_reason=None)
    assert empty.unclassified == {}
    degraded = ClassifyStageOutput(
        verdicts=(),
        usage=(),
        degraded_reason="MODEL_UNAVAILABLE",
        unclassified={"ent_1": "MODEL_UNAVAILABLE"},
    )
    assert ClassifyStageOutput.model_validate_json(degraded.model_dump_json()) == degraded


def test_unpriced_model_is_a_budget_error():
    error = ModelPriceUnknown("claude-x")
    assert isinstance(error, BudgetExceeded)
    assert (error.model, error.code) == ("claude-x", "MODEL_PRICE_UNKNOWN")


def test_attempt_limit_setting_default_and_bounds():
    assert load_settings(BASE).max_attempts_per_job_key == 5
    assert (
        load_settings(BASE | {"CPA_MAX_ATTEMPTS_PER_JOB_KEY": "20"}).max_attempts_per_job_key == 20
    )
    for bad in ("0", "21", "x"):
        with pytest.raises(ConfigError) as caught:
            load_settings(BASE | {"CPA_MAX_ATTEMPTS_PER_JOB_KEY": bad})
        assert caught.value.variable == "CPA_MAX_ATTEMPTS_PER_JOB_KEY"


def test_extra_model_prices_parsed():
    assert load_settings(BASE).extra_model_prices == {}
    assert prices(json.dumps({"m-1": [1, 2.5]})) == {"m-1": (1.0, 2.5)}


@pytest.mark.parametrize(
    "value",
    [
        "not json",
        "[1, 2]",
        '{"m": [0, 1]}',
        '{"m": [1, -1]}',
        '{"m": [1]}',
        '{"m": [1, 2, 3]}',
        '{"m": ["1", "2"]}',
        '{"m": [true, 1]}',
        '{"m": [Infinity, 1]}',
        '{"m": [NaN, 1]}',
        '{"": [1, 2]}',
    ],
)
def test_invalid_extra_model_prices_rejected(value):
    with pytest.raises(ConfigError) as caught:
        prices(value)
    assert caught.value.variable == "CPA_EXTRA_MODEL_PRICES"


def test_policy_stubs_accept_incomplete_files():
    incomplete = frozenset({"AGENTS.md"})
    findings = guard_findings(
        (), (), (RULE,), base_texts={}, head_texts={}, incomplete_files=incomplete
    )
    assert findings == []
    assert dangling_rules((RULE,), (), incomplete_files=incomplete) == []
    assert incomplete_rules((RULE,), incomplete) == ["SEC-1"]
    assert incomplete_rules((RULE,), frozenset({"CLAUDE.md"})) == []


async def test_runtime_job_store_uses_configured_attempt_limit(tmp_path):
    settings = load_settings(
        BASE | {"CPA_MAX_ATTEMPTS_PER_JOB_KEY": "1", "CPA_DB_PATH": str(tmp_path / "w.db")}
    )
    runtime = build_runtime(settings, forge=FakeForge(make_snapshot()), provider=ScriptedProvider())
    try:
        job_id, _ = await runtime.jobs.create_or_get(make_trigger())
        await runtime.jobs.transition(job_id, "FAILED")
        assert await runtime.jobs.create_or_get(make_trigger()) == (job_id, False)
    finally:
        runtime.close()


@pytest.mark.parametrize("outcome", ["reserved", "price_unknown"])
async def test_model_calls_accepts_new_outcomes(tmp_path, outcome):
    db = Database(tmp_path / "m.db")
    db.migrate()

    def insert(conn, value=outcome):
        conn.execute("PRAGMA defer_foreign_keys=ON")
        conn.execute(
            "INSERT INTO model_calls (call_id, job_id, role, provider, model, request_hash,"
            " outcome, started_at) VALUES ('c', 'j', 'classify', 'p', 'm', 'h', ?, 't')",
            (value,),
        )
        conn.execute("DELETE FROM model_calls")

    await db.write(insert)
    with pytest.raises(sqlite3.IntegrityError):
        await db.write(lambda c: insert(c, "guessed"))
    db.close()


async def test_deliveries_counts_repeats(tmp_path):
    db = Database(tmp_path / "d.db")
    db.migrate()
    await db.write(
        lambda c: c.execute(
            "INSERT INTO deliveries (delivery_id, event, repo, received_at, payload_json,"
            " outcome) VALUES ('d', 'pull_request', 'o/r', 't', '{}', 'ignored')"
        )
    )
    row = await db.read(
        lambda c: c.execute("SELECT received_count, last_received_at FROM deliveries").fetchone()
    )
    assert tuple(row) == (1, None)
    db.close()
