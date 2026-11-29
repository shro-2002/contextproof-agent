"""The Anthropic adapter and the only module that imports the model SDK (MPI section 5.1).

One attempt per request; the only second request is the refusal retry. A failed but billed call
carries `context["usage"]`. The raw body is read so `stop_reason` comes first (ADR-025).
"""

import logging
from collections.abc import Mapping
from typing import Literal, Self

import anthropic
from pydantic import SecretStr, ValidationError

from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import Settings
from contextproof_agent.domain.errors import (
    ConfigError,
    EgressBlocked,
    ModelError,
    ModelOutputTruncated,
    ModelPermanentError,
    ModelRefusal,
    ModelRetryableError,
    ModelSchemaError,
)
from contextproof_agent.model.pricing import cost_usd, price_for
from contextproof_agent.model.prompts import SYSTEM_PROMPTS, render_envelope
from contextproof_agent.model.provider import (
    ClassifyOutput,
    ClassifyRequest,
    ClassifyResult,
    ModelUsage,
    Role,
    VerifyOutput,
    VerifyRequest,
    VerifyResult,
)
from contextproof_agent.model.registry import MAX_OUTPUT_TOKENS, SERVER_FALLBACK_MODELS
from contextproof_agent.model.replay_provider import (
    MODEL_ID_PATTERN,
    TRUNCATED,
    request_hash,
    write_replay_fixture,
)
from contextproof_agent.model.usage import MAX_TOKENS, reported_usage
from contextproof_agent.security.egress import EgressClient
from contextproof_agent.security.redact import redact

BASE_URL = "https://api.anthropic.com"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
WIRE_MODELS = {"classify": ClassifyOutput, "verify": VerifyOutput}
TRUNCATED_STOPS = frozenset({"max_tokens", "model_context_window_exceeded"})
RETRYABLE_STATUSES = frozenset({408, 409, 429})
FIRST_SERVER_ERROR = 500  # 5xx and connection failures are retryable too
CACHE_FIELDS = ("cache_creation_input_tokens", "cache_read_input_tokens")
INVALID = -1  # what `reported_usage` replaces with the estimate

logger = logging.getLogger(__name__)

Request = ClassifyRequest | VerifyRequest
Output = ClassifyOutput | VerifyOutput
Recorded = ClassifyResult | VerifyResult | Literal["truncated"]


def sdk_client(
    api_key: SecretStr, egress: EgressClient, *, timeout_s: float, base_url: str | None = None
) -> anthropic.AsyncAnthropic:
    """Behind the egress allowlist, no SDK retries, and no base URL read from the environment."""
    return anthropic.AsyncAnthropic(
        api_key=api_key.get_secret_value(),
        base_url=base_url or BASE_URL,
        max_retries=0,
        timeout=timeout_s,
        http_client=egress.sdk_http_client(),
    )


def request_params(
    role: Role, request: Request, model: str, *, fallback: bool, effort: str | None
) -> dict:
    """No tools; `output_config.format` is the body `messages.parse(output_format=...)` builds."""
    schema = anthropic.transform_schema(WIRE_MODELS[role])
    params = {
        "model": model,
        "max_tokens": MAX_OUTPUT_TOKENS,
        "system": SYSTEM_PROMPTS[role],
        "messages": [{"role": "user", "content": render_envelope(request)}],
        "output_config": {"format": {"type": "json_schema", "schema": schema}},
    }
    if effort:
        params["output_config"]["effort"] = effort
    if fallback:
        params |= {"betas": [FALLBACK_BETA], "fallbacks": "default"}
    return params


async def send_raw(client: anthropic.AsyncAnthropic, params: dict) -> object:
    """The decoded response body. `fallbacks` exists only on the beta messages resource."""
    messages = client.beta.messages if "fallbacks" in params else client.messages
    raw = await messages.with_raw_response.create(**params)
    return raw.http_response.json()


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and 0 <= value <= MAX_TOKENS else None


def _total(values: list) -> float | None:
    return None if None in values else sum(values)


def _model_id(value: object, default: str) -> str:
    return value if isinstance(value, str) and MODEL_ID_PATTERN.fullmatch(value) else default


def _hop_usage(hop: object, requested: str, extra: Mapping) -> tuple:
    """(input, output, cost) of one billed attempt; None where the response is unusable."""
    hop = hop if isinstance(hop, dict) else {}
    # ponytail: cached tokens are priced as plain input; no request asks for caching.
    inputs = [hop.get("input_tokens"), *(hop.get(name) or 0 for name in CACHE_FIELDS)]
    tokens_in = _total([_count(value) for value in inputs])
    tokens_out = _count(hop.get("output_tokens"))
    model = _model_id(hop.get("model"), requested)
    price = price_for(model, extra) or price_for(requested, extra)
    if price is None or tokens_in is None or tokens_out is None:
        return tokens_in, tokens_out, None
    return tokens_in, tokens_out, cost_usd(price, tokens_in, tokens_out)


def billed_usage(body: dict, requested: str, extra: Mapping) -> ModelUsage:
    """All billed attempts; an unlisted or unnamed model is priced as the requested one."""
    answered = _model_id(body.get("model"), requested)
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    hops = usage.get("iterations")
    if not isinstance(hops, list) or not hops:
        hops = [usage | {"model": answered}]
    columns = zip(*(_hop_usage(hop, requested, extra) for hop in hops), strict=True)
    tokens_in, tokens_out, cost = (_total(list(column)) for column in columns)
    return reported_usage("anthropic", answered, tokens_in, tokens_out, cost)


def _plus(first: float, second: float) -> float:
    return first + second if min(first, second) >= 0 else INVALID


def _combined(first: ModelUsage, second: ModelUsage) -> ModelUsage:
    """Both attempts of a retried call, under the model that answered last."""
    names = ("input_tokens", "output_tokens", "cost_usd")
    sums = (_plus(getattr(first, name), getattr(second, name)) for name in names)
    return reported_usage(second.provider, second.model, *sums)


def _billed[ErrorT: ModelError](error: ErrorT, usage: ModelUsage) -> ErrorT:
    error.context["usage"] = usage
    return error


def answer_text(body: dict) -> str:
    """The answering model's text: whatever a declined model wrote precedes a fallback block."""
    content = body.get("content")
    blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    switches = (i for i, block in enumerate(blocks) if block.get("type") == "fallback")
    start = max(switches, default=-1) + 1
    return "".join(str(b.get("text", "")) for b in blocks[start:] if b.get("type") == "text")


def _read_answer(role: Role, body: dict, usage: ModelUsage) -> Output:
    """`stop_reason` first; only a complete, unrefused answer is validated."""
    stop = body.get("stop_reason")
    if stop in TRUNCATED_STOPS:
        raise ModelOutputTruncated(usage=usage)
    if stop == "refusal":
        details = body.get("stop_details")
        category = details.get("category") if isinstance(details, dict) else None
        raise _billed(ModelRefusal(category if isinstance(category, str) else None), usage)
    text = answer_text(body)
    try:
        return WIRE_MODELS[role].model_validate_json(text)
    except ValidationError as err:
        raise _billed(ModelSchemaError(text), usage) from err


def _typed_error(err: anthropic.APIError, secrets: tuple[str, ...]) -> ModelError:
    status = getattr(err, "status_code", None)
    context = {"error": type(err).__name__, "status": status}
    if isinstance(err.__cause__, EgressBlocked):  # the SDK reports it as a connection error
        return ModelPermanentError("model request blocked by egress", **context)
    message = redact(f"{type(err).__name__} status={status}: {err}", secrets)
    is_server_error = status is not None and status >= FIRST_SERVER_ERROR
    is_connection_error = isinstance(err, anthropic.APIConnectionError)
    is_transient = is_connection_error or is_server_error or status in RETRYABLE_STATUSES
    kind = ModelRetryableError if is_transient else ModelPermanentError
    return kind(message, **context)


class AnthropicProvider:
    name = "anthropic"
    supports: frozenset[Role] = frozenset({"classify", "verify"})

    def __init__(self, settings: Settings, egress: EgressClient, audit: AuditLog) -> None:
        if settings.anthropic_api_key is None:
            raise ConfigError("ANTHROPIC_API_KEY", "required when a role uses anthropic")
        self.settings = settings
        self.egress = egress  # owned and closed by the composition root (ADR-025)
        self.audit = audit

    @classmethod
    def from_settings(cls, settings: Settings, *, egress: EgressClient, audit: AuditLog) -> Self:
        return cls(settings, egress, audit)

    async def classify(
        self, req: ClassifyRequest, *, model: str, timeout_s: float
    ) -> ClassifyResult:
        return await self._call("classify", ClassifyResult, req, model=model, timeout_s=timeout_s)

    async def verify(self, req: VerifyRequest, *, model: str, timeout_s: float) -> VerifyResult:
        return await self._call("verify", VerifyResult, req, model=model, timeout_s=timeout_s)

    async def _call[ResultT: (ClassifyResult, VerifyResult)](
        self, role: Role, kind: type[ResultT], req: Request, *, model: str, timeout_s: float
    ) -> ResultT:
        """Answers and truncations are recorded under the requested model's hash (R2-07)."""
        req_hash = request_hash(role, model, req.payload)
        try:
            output, usage = await self._answer(role, req, model, timeout_s)
        except ModelOutputTruncated as err:
            err.context["request_hash"] = req_hash
            await self._record(role, req, req_hash, TRUNCATED, model=err.context["usage"].model)
            raise
        result = kind(output=output, usage=usage, request_hash=req_hash)
        await self._record(role, req, req_hash, result, model=usage.model)
        return result

    async def _answer(
        self, role: Role, req: Request, model: str, timeout_s: float
    ) -> tuple[Output, ModelUsage]:
        """One attempt, plus one refusal retry for a model without server-side fallback."""
        try:
            return await self._attempt(role, req, model, timeout_s)
        except ModelRefusal as refused:
            other = self._retry_model(role, model)
            if other is None:
                raise
            first = refused.context["usage"]
        logger.warning("%s refused the %s request; one retry with %s", model, role, other)
        try:
            output, usage = await self._attempt(role, req, other, timeout_s)
        except ModelError as err:
            if second := err.context.get("usage"):
                err.context["usage"] = _combined(first, second)
            raise
        return output, _combined(first, usage)

    def _retry_model(self, role: Role, model: str) -> str | None:
        """The other role's model, when this one has no server fallback (MPI section 5.1)."""
        settings = self.settings
        other = settings.verifier_model if role == "classify" else settings.classifier_model
        if model in SERVER_FALLBACK_MODELS or other == model:
            return None
        if price_for(other, settings.extra_model_prices) is None:
            logger.warning("no refusal retry: model %s has no price", other)
            return None
        return other

    async def _attempt(
        self, role: Role, req: Request, model: str, timeout_s: float
    ) -> tuple[Output, ModelUsage]:
        settings = self.settings
        key, base_url = settings.anthropic_api_key, settings.anthropic_base_url
        client = sdk_client(key, self.egress, timeout_s=timeout_s, base_url=base_url)
        # The role's effort, also when the other role's model answers it.
        efforts = {"classify": settings.classifier_effort, "verify": settings.verifier_effort}
        fallback = model in SERVER_FALLBACK_MODELS
        params = request_params(role, req, model, fallback=fallback, effort=efforts[role])
        try:
            body = await send_raw(client, params)
        except anthropic.APIError as err:
            # `from None`: the SDK error and its causes can quote request headers.
            raise _typed_error(err, self.settings.secret_values()) from None
        except ValueError as err:  # a success status with a body that is not JSON
            raise ModelSchemaError("response body is not JSON") from err
        if not isinstance(body, dict):
            raise ModelSchemaError("response body is not an object")
        usage = billed_usage(body, model, settings.extra_model_prices)
        return _read_answer(role, body, usage), usage

    async def _record(
        self, role: Role, req: Request, req_hash: str, answer: Recorded, *, model: str
    ) -> None:
        """The payload is already redacted. A failed write never loses a paid answer."""
        if not self.settings.record_replay:
            return
        payload, directory = req.payload.model_dump(mode="json"), self.settings.replay_dir
        try:
            write_replay_fixture(role, req_hash, payload, answer, directory, recorded_model=model)
        except (OSError, ValueError) as err:
            failure = {"role": role, "request_hash": req_hash, "error": type(err).__name__}
            await self.audit.append(
                "model", "replay.fixture_write_failed", failure, req.meta.run_id
            )
