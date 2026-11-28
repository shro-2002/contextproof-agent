"""Provider registry and the metered provider (MPI sections 3 and 5)."""

import asyncio
import importlib
import logging
from collections.abc import Awaitable, Callable
from functools import partial
from typing import TypeVar

from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import Settings
from contextproof_agent.domain.errors import (
    BudgetExceeded,
    ConfigError,
    KillSwitchEngaged,
    ModelOutputTruncated,
    ModelPriceUnknown,
    ModelRefusal,
    ModelRetryableError,
    ModelSchemaError,
    ReplayMiss,
)
from contextproof_agent.model.ledger import BudgetGuard, Call
from contextproof_agent.model.pricing import CHARS_PER_TOKEN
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
from contextproof_agent.model.usage import check_usage, unbuildable_fields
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
# These cost nothing, so they skip admission; every other provider is paid (MPI section 3).
FREE_PROVIDERS = frozenset({"replay", "scripted"})

OUTCOMES: tuple[tuple[type[BaseException], str], ...] = (
    (ModelPriceUnknown, "price_unknown"),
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
        req_hash = request_hash(role, model, req.payload)
        call = Call(req.meta.run_id, role, self.name, model, req_hash, self.db.now())
        # ponytail: the estimate counts the payload, not the system prompt (WP-18), which is
        # tiny next to the 16,000 output tokens assumed.
        prompt_chars = len(req.payload.model_dump_json())
        # What replaces a usage value the provider reports wrongly; free until reserved.
        estimate = ModelUsage(
            provider=self.name,
            model=model,
            input_tokens=prompt_chars // CHARS_PER_TOKEN,
            output_tokens=MAX_OUTPUT_TOKENS,
            cost_usd=0.0,
        )
        if self.name in FREE_PROVIDERS:
            return await self._send(call, send, estimate, held=None)
        held = await self._reserve(call, prompt_chars)
        estimate = estimate.model_copy(update={"cost_usd": held})
        return await self._send(call, send, estimate, held=held)

    async def _reserve(self, call: Call, prompt_chars: int) -> float:
        try:
            return await self.guard.reserve(call, prompt_chars, MAX_OUTPUT_TOKENS)
        except asyncio.CancelledError:
            await self.guard.release(call)  # cancelled before dispatch
            raise

    async def _send(
        self,
        call: Call,
        send: Callable[[], Awaitable[ResultT]],
        estimate: ModelUsage,
        *,
        held: float | None,
    ) -> ResultT:
        """Dispatch and close the row. `held` is the reservation; None for a free provider."""
        try:
            result = await send()
        except BaseException as err:  # cancellation must leave a row too
            await self._close_failed(call, err, estimate, held)
            raise
        usage = await self._close(call, "ok", result.usage, estimate, held)
        return result.model_copy(update={"usage": usage})

    async def _close_failed(
        self, call: Call, error: BaseException, estimate: ModelUsage, held: float | None
    ) -> None:
        if held is not None and isinstance(error, KillSwitchEngaged):
            await self.guard.release(call)  # refused before dispatch
            return
        unbuildable = unbuildable_fields(error)
        outcome = "schema_error" if unbuildable else _outcome(error)
        # A dispatched call may have been billed, so without usage the reservation stands.
        await self._close(call, outcome, _billed_usage(error), estimate, held)
        if unbuildable:
            await self.guard.report_invalid(call.run_id, call.model, unbuildable)
            raise ModelSchemaError("invalid model usage") from error

    async def _close(
        self,
        call: Call,
        outcome: str,
        reported: ModelUsage | None,
        estimate: ModelUsage,
        held: float | None,
    ) -> ModelUsage | None:
        """Check the usage, then finish the row. Only checked values reach the ledger."""
        usage, invalid = check_usage(reported, estimate)
        if held is None:
            await self.guard.record(call, outcome, usage)
        else:
            await self.guard.settle(call, outcome, usage, held)
        if invalid:
            await self.guard.report_invalid(call.run_id, usage.model, invalid)
        return usage
