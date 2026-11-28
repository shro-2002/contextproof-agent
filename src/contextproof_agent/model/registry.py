"""Provider registry, budget guard and model-call ledger (MPI sections 3 and 5)."""

import asyncio
import importlib
import logging
import uuid
from collections.abc import Awaitable, Callable
from functools import partial
from typing import NamedTuple, TypeVar

from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import Settings
from contextproof_agent.domain.errors import (
    BudgetExceeded,
    ConfigError,
    ModelOutputTruncated,
    ModelRefusal,
    ModelRetryableError,
    ModelSchemaError,
    ReplayMiss,
)
from contextproof_agent.model.pricing import estimate_usd, is_priced
from contextproof_agent.model.provider import (
    ClassifyRequest,
    ClassifyResult,
    ModelProvider,
    ModelUsage,
    Role,
    VerifyRequest,
    VerifyResult,
)
from contextproof_agent.model.replay_provider import ReplayProvider, request_hash
from contextproof_agent.store.db import Database

# Classes are named by import string, so adding an adapter does not edit this factory.
PROVIDERS = {
    "replay": "contextproof_agent.model.replay_provider:ReplayProvider",
    "anthropic": "contextproof_agent.model.anthropic_provider:AnthropicProvider",
}
PROVIDER_VARIABLES = {"classify": "CPA_CLASSIFIER_PROVIDER", "verify": "CPA_VERIFIER_PROVIDER"}
# Models with server-side refusal fallback (MPI 5.1); membership is confirmed by WP-17's probe.
SERVER_FALLBACK_MODELS = frozenset({"claude-sonnet-5-5"})
MAX_OUTPUT_TOKENS = 16_000
DATE_CHARS = len("YYYY-MM-DD")

OUTCOMES: tuple[tuple[type[BaseException], str], ...] = (
    (BudgetExceeded, "budget_exceeded"),
    (ReplayMiss, "replay_miss"),
    (ModelOutputTruncated, "truncated"),
    (ModelSchemaError, "schema_error"),
    (ModelRefusal, "refusal"),
    (ModelRetryableError, "retryable_error"),
    (TimeoutError, "retryable_error"),
    (asyncio.CancelledError, "cancelled"),
)
UNCLASSIFIED_OUTCOME = "permanent_error"

RUN_SPEND = "SELECT COALESCE(SUM(cost_usd), 0) FROM model_calls WHERE job_id = ?"
DAY_SPEND = "SELECT COALESCE(SUM(cost_usd), 0) FROM model_calls WHERE substr(started_at, 1, ?) = ?"
INSERT_CALL = (
    "INSERT INTO model_calls (call_id, job_id, role, provider, model, request_hash,"
    " input_tokens, output_tokens, cost_usd, outcome, started_at, finished_at)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)

ResultT = TypeVar("ResultT", ClassifyResult, VerifyResult)

logger = logging.getLogger(__name__)


def get_provider(role: Role, settings: Settings) -> tuple[ModelProvider, str]:
    """Return (provider, model id) for `role`.

    A live provider refuses every call until wrapped in `MeteredProvider`, which adds the
    budget guard and ledger. Replay costs nothing and also answers unwrapped.
    """
    name, model = (
        (settings.classifier_provider, settings.classifier_model)
        if role == "classify"
        else (settings.verifier_provider, settings.verifier_model)
    )
    variable = PROVIDER_VARIABLES[role]
    provider = _provider_class(name, variable).from_settings(settings)
    if role not in provider.supports:
        raise ConfigError(variable, f"provider {name!r} does not support the {role} role")
    if settings.mode == "github" and name == "replay":
        logger.warning("%s is replay in github mode: verdicts come from recorded files", variable)
    if name != ReplayProvider.name:
        provider = _UnmeteredLiveProvider(provider, variable)
    return provider, model


class _UnmeteredLiveProvider:
    """A live provider as the factory hands it out: no call without the budget guard."""

    def __init__(self, inner: ModelProvider, variable: str) -> None:
        self.inner = inner
        self.name = inner.name
        self.supports = inner.supports
        self.variable = variable

    async def classify(
        self, req: ClassifyRequest, *, model: str, timeout_s: float
    ) -> ClassifyResult:
        raise ConfigError(self.variable, "a live provider must be wrapped in MeteredProvider")

    async def verify(self, req: VerifyRequest, *, model: str, timeout_s: float) -> VerifyResult:
        raise ConfigError(self.variable, "a live provider must be wrapped in MeteredProvider")


def _provider_class(name: str, variable: str) -> type:
    module_name, _, class_name = PROVIDERS[name].partition(":")
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as err:
        if err.name != module_name:
            raise  # a dependency of the adapter is missing; do not disguise it
        raise ConfigError(variable, f"provider {name!r} is not available") from err
    return getattr(module, class_name)


class BudgetGuard:
    """Run and UTC-day spend caps, checked before a call is made (MPI section 3)."""

    def __init__(self, db: Database, audit: AuditLog, settings: Settings) -> None:
        self.db = db
        self.audit = audit
        self.settings = settings

    async def check(
        self, run_id: str, prompt_chars: int, max_output_tokens: int, model: str
    ) -> None:
        """Raise BudgetExceeded if spend so far plus this call's estimate passes a cap."""
        estimate = estimate_usd(model, prompt_chars, max_output_tokens)
        run_spent, day_spent = await self._spent(run_id)
        caps = (
            ("run", run_spent, self.settings.max_run_cost_usd),
            ("day", day_spent, self.settings.max_daily_cost_usd),
        )
        for scope, spent, limit in caps:
            if spent + estimate > limit:
                details = {"scope": scope, "spent": spent, "limit": limit}
                await self.audit.append("system", "budget.exceeded", details, run_id)
                raise BudgetExceeded(f"{scope} budget exceeded", **details)

    async def _spent(self, run_id: str) -> tuple[float, float]:
        today = self.db.now()[:DATE_CHARS]
        return await self.db.read(
            lambda conn: (
                conn.execute(RUN_SPEND, (run_id,)).fetchone()[0],
                conn.execute(DAY_SPEND, (DATE_CHARS, today)).fetchone()[0],
            )
        )


class _Call(NamedTuple):
    run_id: str
    role: Role
    model: str
    request_hash: str
    started_at: str


def _outcome(error: BaseException) -> str:
    matches = (outcome for kind, outcome in OUTCOMES if isinstance(error, kind))
    return next(matches, UNCLASSIFIED_OUTCOME)


def _billed_usage(error: BaseException) -> ModelUsage | None:
    """A live adapter attaches `context["usage"]` when a failed call was still billed."""
    usage = getattr(error, "context", {}).get("usage")
    return usage if isinstance(usage, ModelUsage) else None


class MeteredProvider:
    """A provider behind the budget guard that records one `model_calls` row per call."""

    def __init__(
        self, inner: ModelProvider, db: Database, audit: AuditLog, settings: Settings
    ) -> None:
        self.inner = inner.inner if isinstance(inner, _UnmeteredLiveProvider) else inner
        self.name = inner.name
        self.supports = inner.supports
        self.db = db
        self.audit = audit
        self.guard = BudgetGuard(db, audit, settings)

    async def classify(
        self, req: ClassifyRequest, *, model: str, timeout_s: float
    ) -> ClassifyResult:
        send = partial(self.inner.classify, req, model=model, timeout_s=timeout_s)
        return await self._call("classify", model, req, send)

    async def verify(self, req: VerifyRequest, *, model: str, timeout_s: float) -> VerifyResult:
        send = partial(self.inner.verify, req, model=model, timeout_s=timeout_s)
        return await self._call("verify", model, req, send)

    async def _call(
        self,
        role: Role,
        model: str,
        req: ClassifyRequest | VerifyRequest,
        send: Callable[[], Awaitable[ResultT]],
    ) -> ResultT:
        run_id = req.meta.run_id
        req_hash = request_hash(role, model, req.payload)
        call = _Call(run_id, role, model, req_hash, self.db.now())
        # ponytail: the estimate counts the payload, not the system prompt (WP-18), which is
        # tiny next to the 16,000 output tokens assumed.
        prompt_chars = len(req.payload.model_dump_json())
        try:
            await self.guard.check(run_id, prompt_chars, MAX_OUTPUT_TOKENS, model)
            result = await send()
        except BaseException as err:  # cancellation must leave a row too
            await self._record(call, _outcome(err), _billed_usage(err))
            raise
        await self._record(call, "ok", result.usage)
        return result

    async def _record(self, call: _Call, outcome: str, usage: ModelUsage | None) -> None:
        used = usage or ModelUsage(
            provider=self.name, model=call.model, input_tokens=0, output_tokens=0, cost_usd=0.0
        )
        row = (
            f"call_{uuid.uuid4().hex}", call.run_id, call.role, used.provider, used.model,
            call.request_hash, used.input_tokens, used.output_tokens, used.cost_usd, outcome,
            call.started_at, self.db.now(),
        )  # fmt: skip
        await self.db.write(lambda conn: conn.execute(INSERT_CALL, row))
        if usage and usage.provider != ReplayProvider.name and not is_priced(usage.model):
            payload = {"model": usage.model}
            await self.audit.append("model", "model.price_unknown", payload, call.run_id)
