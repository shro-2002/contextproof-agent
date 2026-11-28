import pytest

from contextproof_agent.domain.errors import (
    BudgetExceeded,
    ForgePermanentError,
    ForgeRetryableError,
    ModelOutputTruncated,
    ModelPermanentError,
    ModelPriceUnknown,
    ModelRefusal,
    ModelRetryableError,
    ModelSchemaError,
    PolicyViolation,
    ReplayMiss,
)
from contextproof_agent.runtime.retry import RetryPolicy, degraded_reason, failure_reason


def policy(jitter: float = 1.0) -> RetryPolicy:
    return RetryPolicy(jitter=lambda low, high: jitter)


@pytest.mark.parametrize(
    ("error", "decision"),
    [
        (ForgeRetryableError("later"), "retry"),
        (ModelRetryableError("later"), "retry"),
        (ForgePermanentError("no"), "fail"),
        (PolicyViolation("no"), "fail"),
        (RuntimeError("bug"), "fail"),
        (BudgetExceeded("spent"), "degrade"),
        (ModelPriceUnknown("m"), "degrade"),
        (ModelRefusal(), "degrade"),
        (ModelSchemaError("{}"), "degrade"),
        (ModelOutputTruncated("cut"), "degrade"),
        (ModelPermanentError("no"), "degrade"),
        (ReplayMiss("abc"), "degrade"),
    ],
)
def test_classify(error, decision):
    assert policy().classify(error) == decision


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (BudgetExceeded("spent"), "BUDGET_EXCEEDED"),
        (ModelPriceUnknown("m"), "BUDGET_EXCEEDED"),
        (ModelRefusal(), "MODEL_REFUSED"),
        (ModelSchemaError("{}"), "SCHEMA_INVALID"),
        (ModelOutputTruncated("cut"), "SCHEMA_INVALID"),
        (ReplayMiss("abc"), "MODEL_UNAVAILABLE"),
        (ModelRetryableError("later"), "MODEL_UNAVAILABLE"),
    ],
)
def test_degraded_reason(error, reason):
    assert degraded_reason(error) == reason


def test_backoff_two_then_eight_seconds_then_gives_up():
    assert [policy().delay(attempt, None) for attempt in (1, 2, 3)] == [2.0, 8.0, None]


def test_backoff_jitter_bounds_come_from_the_spec():
    bounds = []
    RetryPolicy(jitter=lambda low, high: bounds.append((low, high)) or 1.0).delay(1, None)
    assert bounds == [(0.8, 1.2)]


def test_retry_after_honoured_up_to_the_limit():
    assert policy().delay(1, 120.0) == 120.0
    assert policy().delay(1, 121.0) is None
    assert policy().delay(3, 1.0) is None


def test_failure_reason_trusts_only_our_error_codes():
    foreign = RuntimeError("library")
    foreign.code = 42

    assert failure_reason(foreign) == "UNEXPECTED_ERROR"
    assert failure_reason(PolicyViolation("no")) == "POLICY_VIOLATION"
    assert failure_reason(ForgeRetryableError("x", retry_after_s=121)) == "RATE_LIMITED_LONG"
