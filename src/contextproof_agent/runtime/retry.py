"""Retry policy and error classification (AGENT_STATE_MACHINE sections 4.2 and 5)."""

import random
from collections.abc import Callable
from typing import Literal

from contextproof_agent.domain.errors import (
    BudgetExceeded,
    ContextProofError,
    ForgeRetryableError,
    ModelError,
    ModelOutputTruncated,
    ModelRefusal,
    ModelRetryableError,
    ModelSchemaError,
)

MAX_ATTEMPTS = 3
BACKOFF_BASE_S = 2
BACKOFF_FACTOR = 4
MAX_BACKOFF_S = 60
JITTER = (0.8, 1.2)
MAX_RETRY_AFTER_S = 120
DEGRADED_REASONS: tuple[tuple[type[ModelError], str], ...] = (
    (BudgetExceeded, "BUDGET_EXCEEDED"),
    (ModelRefusal, "MODEL_REFUSED"),
    (ModelSchemaError, "SCHEMA_INVALID"),
    (ModelOutputTruncated, "SCHEMA_INVALID"),
)

Decision = Literal["retry", "fail", "degrade"]


class RetryPolicy:
    def __init__(self, jitter: Callable[[float, float], float] = random.uniform) -> None:
        self._jitter = jitter

    def classify(self, exc: BaseException) -> Decision:
        """`degrade` applies to model stages only; anywhere else the worker fails the run."""
        if isinstance(exc, ForgeRetryableError | ModelRetryableError):
            return "retry"
        return "degrade" if isinstance(exc, ModelError) else "fail"

    def delay(self, attempt: int, retry_after_s: float | None) -> float | None:
        """Seconds to wait after failed try number `attempt`; None means do not retry."""
        if attempt >= MAX_ATTEMPTS:
            return None
        if retry_after_s is not None:
            return retry_after_s if retry_after_s <= MAX_RETRY_AFTER_S else None
        backoff = BACKOFF_BASE_S * BACKOFF_FACTOR ** (attempt - 1)
        return min(MAX_BACKOFF_S, backoff) * self._jitter(*JITTER)


def degraded_reason(exc: BaseException) -> str:
    """Why a model stage produced no verdicts (AGENT_STATE_MACHINE section 4.2)."""
    matches = (reason for kind, reason in DEGRADED_REASONS if isinstance(exc, kind))
    return next(matches, "MODEL_UNAVAILABLE")


def failure_reason(exc: BaseException) -> str:
    """The `jobs.reason_code` of a failed run."""
    retry_after = getattr(exc, "retry_after_s", None)
    if retry_after is not None and retry_after > MAX_RETRY_AFTER_S:
        return "RATE_LIMITED_LONG"
    # Only our own errors: a library's `code` attribute may be anything.
    return exc.code if isinstance(exc, ContextProofError) else "UNEXPECTED_ERROR"
