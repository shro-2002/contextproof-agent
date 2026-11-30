"""WP-17: the Anthropic adapter against the real SDK, stubbed at the HTTP transport.

MPI section 6 items 1-8 for the `anthropic` provider live here, because
`test_provider_contract.py` belongs to WP-16.
"""

import contextlib
import json
import traceback
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from contextproof_agent.cli import EXIT_CONFIG, main
from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import (
    BudgetExceeded,
    ConfigError,
    ModelOutputTruncated,
    ModelPermanentError,
    ModelRefusal,
    ModelRetryableError,
    ModelSchemaError,
)
from contextproof_agent.domain.models import Label
from contextproof_agent.model import registry
from contextproof_agent.model.anthropic_provider import AnthropicProvider
from contextproof_agent.model.ledger import BudgetGuard
from contextproof_agent.model.prompts import SYSTEM_PROMPTS, render_envelope
from contextproof_agent.model.provider import ClassifyOutput
from contextproof_agent.model.registry import (
    MAX_OUTPUT_TOKENS,
    MeteredProvider,
    get_provider,
)
from contextproof_agent.model.replay_provider import ReplayProvider, request_hash
from contextproof_agent.runtime.wiring import build_runtime
from contextproof_agent.security.egress import DEFAULT_ALLOWED_HOSTS, EgressClient
from tests.helpers.builders import SECRET, make_snapshot
from tests.helpers.fake_forge import FakeForge
from tests.unit.model.support import (
    HAIKU,
    SONNET,
    FakeProvider,
    classify_request,
    classify_result,
    expected_estimate,
    ledger,
    verify_request,
    verify_result,
)

# Assembled at run time so no key-shaped literal sits in the repository.
KEY = "-".join(("sk", "ant", "api03", "x" * 32))
OPUS = "claude-opus-5-5"
SONNET_FALLBACK = "claude-sonnet-5"  # what the server may answer with; not in our price table
SONNET_PRICE, HAIKU_PRICE = (2.0, 10.0), (0.1, 0.5)
INPUT, OUTPUT = 1000, 100
REQUESTS = {"classify": classify_request, "verify": verify_request}
RESULTS = {"classify": classify_result, "verify": verify_result}


def usd(price, input_tokens=INPUT, output_tokens=OUTPUT) -> float:
    return (input_tokens * price[0] + output_tokens * price[1]) / 1_000_000


def answer_text(role="classify", *refs) -> str:
    return RESULTS[role](*refs).output.model_dump_json()


def message(model=SONNET, text=None, *, stop="end_turn", content=None, **extra) -> dict:
    blocks = [{"type": "text", "text": answer_text() if text is None else text}]
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": blocks if content is None else content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": INPUT, "output_tokens": OUTPUT},
    } | extra


def refusal(model=HAIKU, category="cyber") -> dict:
    details = {"type": "refusal", "category": category, "explanation": "declined"}
    return message(model, content=[], stop="refusal", stop_details=details)


class Stub:
    """Answers in order from `replies`: a body, a (status, body) pair, or an exception."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, body = reply if isinstance(reply, tuple) else (200, reply)
        if isinstance(body, bytes):
            return httpx.Response(status, content=body)
        return httpx.Response(status, json=body)

    @property
    def bodies(self) -> list[dict]:
        return [json.loads(request.content) for request in self.sent]


@pytest.fixture
def settings(make_settings):
    def build(**env: str):
        return make_settings(**({"ANTHROPIC_API_KEY": KEY} | env))

    return build


class Events:
    """An audit log stand-in that keeps what was appended."""

    def __init__(self):
        self.rows: list[tuple] = []

    async def append(self, actor, kind, payload, run_id=None):
        self.rows.append((actor, kind, payload, run_id))


def egress_for(stub, hosts=DEFAULT_ALLOWED_HOSTS, audit=None) -> EgressClient:
    return EgressClient(hosts, transport=httpx.MockTransport(stub), audit=audit)


def provider_for(settings, stub, hosts=DEFAULT_ALLOWED_HOSTS, audit=None) -> AnthropicProvider:
    audit = audit or Events()
    return AnthropicProvider.from_settings(settings, egress=egress_for(stub, hosts), audit=audit)


async def call(provider, role="classify", model=SONNET, req=None):
    req = req or REQUESTS[role]("e1")
    return await getattr(provider, role)(req, model=model, timeout_s=30)


# --- success -----------------------------------------------------------------------------


async def test_classify_parses_output_and_usage(settings):
    stub = Stub(message(HAIKU, answer_text("classify", "e1", "e2")))
    req = classify_request("e1", "e2")

    result = await call(provider_for(settings(), stub), model=HAIKU, req=req)

    assert [verdict.ref for verdict in result.output.verdicts] == ["e1", "e2"]
    assert result.output.verdicts[0].label is Label.STALE_FACT
    assert result.request_hash == request_hash("classify", HAIKU, req.payload)
    usage = result.usage
    assert (usage.provider, usage.model) == ("anthropic", HAIKU)
    assert (usage.input_tokens, usage.output_tokens) == (INPUT, OUTPUT)
    assert usage.cost_usd == pytest.approx(usd(HAIKU_PRICE))


async def test_verify_parses_output(settings):
    stub = Stub(message(HAIKU, answer_text("verify", "e1")))

    result = await call(provider_for(settings(), stub), "verify", HAIKU)

    assert [item.ref for item in result.output.verifications] == ["e1"]
    assert stub.bodies[0]["system"] == SYSTEM_PROMPTS["verify"]


async def test_cache_tokens_count_as_input(settings):
    usage = {"input_tokens": 10, "output_tokens": 1, "cache_read_input_tokens": 5}
    stub = Stub(message(HAIKU, usage=usage | {"cache_creation_input_tokens": None}))

    result = await call(provider_for(settings(), stub), model=HAIKU)

    assert result.usage.input_tokens == 15


async def test_long_rationale_and_wild_confidence_are_left_to_the_pipeline(settings):
    verdict = classify_result("e1").output.verdicts[0]
    loose = verdict.model_copy(update={"rationale": "r" * 600, "confidence": 1.7})
    stub = Stub(message(HAIKU, ClassifyOutput(verdicts=[loose]).model_dump_json()))

    result = await call(provider_for(settings(), stub), model=HAIKU)

    assert len(result.output.verdicts[0].rationale) == 600
    assert result.output.verdicts[0].confidence == 1.7


# --- request shape and egress -------------------------------------------------------------


@pytest.mark.parametrize("role", ["classify", "verify"])
@pytest.mark.parametrize("model", [SONNET, HAIKU])
async def test_request_has_no_tools_and_single_user_message(settings, role, model):
    stub = Stub(message(model, answer_text(role, "e1")))
    req = REQUESTS[role]("e1")

    await call(provider_for(settings(), stub), role, model, req)

    body = stub.bodies[0]
    assert not {"tools", "tool_choice", "thinking", "temperature", "mcp_servers"} & set(body)
    assert body["messages"] == [{"role": "user", "content": render_envelope(req)}]
    assert body["system"] == SYSTEM_PROMPTS[role]
    assert "scripts/test.sh" not in body["system"]  # repository data stays in the envelope
    assert (body["model"], body["max_tokens"]) == (model, MAX_OUTPUT_TOKENS)
    assert set(body["output_config"]) == {"effort", "format"}
    assert body["output_config"]["effort"] == "low"
    assert "proposed" not in json.dumps(body["messages"])


async def test_fallback_parameter_only_for_capable_models(settings):
    stub = Stub(message(SONNET), message(HAIKU))
    provider = provider_for(settings(), stub)

    await call(provider, model=SONNET)
    await call(provider, model=HAIKU)

    capable, plain = stub.sent
    assert stub.bodies[0]["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in capable.headers["anthropic-beta"]
    assert "fallbacks" not in stub.bodies[1]
    assert "anthropic-beta" not in plain.headers


async def test_request_body_matches_messages_parse(settings):
    """The adapter sends `create` with the exact body the contract's `parse` call builds."""
    stub = Stub(message(HAIKU), message(HAIKU))
    req = classify_request("e1")
    await call(provider_for(settings(), stub), model=HAIKU, req=req)
    http = httpx.AsyncClient(transport=httpx.MockTransport(stub))

    async with anthropic.AsyncAnthropic(api_key=KEY, http_client=http, max_retries=0) as client:
        await client.messages.parse(
            model=HAIKU, max_tokens=MAX_OUTPUT_TOKENS, system=SYSTEM_PROMPTS["classify"],
            messages=[{"role": "user", "content": render_envelope(req)}],
            output_format=ClassifyOutput, output_config={"effort": "low"}, timeout=30,
        )  # fmt: skip

    assert stub.bodies[0] == stub.bodies[1]


async def test_sdk_client_uses_egress_transport(settings, monkeypatch):
    built: list[dict] = []
    real = anthropic.AsyncAnthropic
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: built.append(kw) or real(**kw))
    stub = Stub(message(HAIKU))
    egress = egress_for(stub)
    http = egress.sdk_http_client()
    monkeypatch.setattr(egress, "sdk_http_client", lambda: http)
    provider = AnthropicProvider.from_settings(settings(), egress=egress, audit=Events())

    await call(provider, model=HAIKU)

    assert built[0]["http_client"] is http
    assert (built[0]["max_retries"], built[0]["timeout"]) == (0, 30)
    assert stub.sent[0].url.host == "api.anthropic.com"
    assert stub.sent[0].headers["x-api-key"] == KEY


async def test_egress_allowlist_blocks_model_traffic(settings):
    stub = Stub(message(HAIKU))
    provider = provider_for(settings(), stub, hosts=frozenset({"api.github.com"}))

    with pytest.raises(ModelPermanentError, match="egress"):
        await call(provider, model=HAIKU)

    assert stub.sent == []


async def test_from_settings_uses_injected_egress_and_audit(settings, monkeypatch):
    stub = Stub(message(HAIKU))
    egress, audit = egress_for(stub), Events()

    def forbidden(*args, **kwargs):
        raise AssertionError("the provider must not build or close an egress client")

    monkeypatch.setattr(EgressClient, "__init__", forbidden)
    monkeypatch.setattr(EgressClient, "aclose", forbidden)

    provider = AnthropicProvider.from_settings(settings(), egress=egress, audit=audit)
    await call(provider, model=HAIKU)

    assert (provider.egress, provider.audit) == (egress, audit)
    assert len(stub.sent) == 1
    assert (provider.name, provider.supports) == ("anthropic", {"classify", "verify"})
    for missing in ({"egress": egress}, {"audit": audit}, {}):
        with pytest.raises(TypeError):
            AnthropicProvider.from_settings(settings(), **missing)


def test_missing_key_is_a_config_error(make_settings):
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        AnthropicProvider.from_settings(make_settings(), egress=egress_for(Stub()), audit=Events())


def runtime_for(tmp_path, **env):
    config = load_settings(
        {
            "GITHUB_WEBHOOK_SECRET": SECRET,
            "CPA_DB_PATH": str(tmp_path / "runtime.db"),
            "CPA_CLASSIFIER_PROVIDER": "anthropic",
            "CPA_VERIFIER_PROVIDER": "anthropic",
            "ANTHROPIC_API_KEY": KEY,
        }
        | env
    )
    return build_runtime(config, forge=FakeForge(make_snapshot()))


def adapters(runtime) -> list[AnthropicProvider]:
    context = runtime.worker._context_for
    job = SimpleNamespace(job_id="j", attempt_no=1, trigger=make_snapshot().trigger, cost_usd=0.0)
    ctx = context(job)
    return [ctx.classifier.inner, ctx.verifier.inner]


async def test_runtime_shares_one_egress_client_with_both_adapters(tmp_path, monkeypatch):
    built: list[frozenset] = []

    def recording(hosts, **kw):
        built.append(hosts)
        return EgressClient(hosts, **kw)

    monkeypatch.setattr("contextproof_agent.runtime.wiring.EgressClient", recording)
    runtime = runtime_for(
        tmp_path,
        CPA_EGRESS_EXTRA_HOSTS="proxy.example.invalid",
        ANTHROPIC_BASE_URL="https://proxy.example.invalid",
    )

    classifier, verifier = adapters(runtime)

    assert built == [DEFAULT_ALLOWED_HOSTS | {"proxy.example.invalid"}]
    assert classifier.egress is verifier.egress is runtime.egress
    assert classifier.audit is verifier.audit is runtime.audit
    await runtime.aclose()


async def test_blocked_sdk_request_audited(tmp_path):
    """The runtime's own egress client and audit log, with a host that is not allowed."""
    runtime = runtime_for(tmp_path)
    provider, _ = adapters(runtime)
    blocked = provider.settings.model_copy(
        update={"anthropic_base_url": "https://evil.example.invalid"}
    )
    provider.settings = blocked

    with pytest.raises(ModelPermanentError, match="egress"):
        await call(provider, model=HAIKU)

    (event,) = [e for e in runtime.audit.events if e.type == "egress.blocked"]
    assert event.payload["host"] == "evil.example.invalid"
    await runtime.aclose()


async def test_runtime_aclose_closes_egress(tmp_path):
    runtime = runtime_for(tmp_path)
    provider, _ = adapters(runtime)
    http = provider.egress

    await runtime.aclose()

    with pytest.raises(RuntimeError):
        await http.request("GET", "https://api.github.com/")


@pytest.mark.parametrize("role", ["classify", "verify"])
def test_factory_forwards_egress_and_audit_to_live_providers_only(settings, monkeypatch, role):
    seen: list[tuple[str, dict]] = []

    def spy(name):
        def from_settings(config, **live):
            seen.append((name, live))
            return FakeProvider()

        return staticmethod(from_settings)

    monkeypatch.setattr(FakeProvider, "from_settings", spy("live"))
    monkeypatch.setattr(ReplayProvider, "from_settings", spy("replay"))
    monkeypatch.setitem(registry.PROVIDERS, "anthropic", "tests.unit.model.support:FakeProvider")
    live = {"egress": object(), "audit": object()}
    both = {"CPA_CLASSIFIER_PROVIDER": "anthropic", "CPA_VERIFIER_PROVIDER": "anthropic"}

    get_provider(role, settings(**both), **live)
    get_provider(role, settings(), **live)

    assert seen == [("live", live), ("replay", {})]


def test_unallowlisted_base_url_exit_78(monkeypatch, tmp_path):
    env = {"GITHUB_WEBHOOK_SECRET": SECRET, "ANTHROPIC_BASE_URL": "https://evil.example.invalid"}
    with pytest.raises(ConfigError, match="ANTHROPIC_BASE_URL"):
        load_settings(env)
    monkeypatch.chdir(tmp_path)
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    assert main(["--version"]) == EXIT_CONFIG


# --- truncation, schema and errors --------------------------------------------------------


@pytest.mark.parametrize("stop", ["max_tokens", "model_context_window_exceeded"])
async def test_max_tokens_raises_truncated(settings, stop):
    stub = Stub(message(HAIKU, '{"verdicts": [{"ref": "e1', stop=stop))

    with pytest.raises(ModelOutputTruncated) as caught:
        await call(provider_for(settings(), stub), model=HAIKU)

    assert caught.value.context["usage"].cost_usd == pytest.approx(usd(HAIKU_PRICE))
    assert len(stub.sent) == 1


@pytest.mark.parametrize(
    "body",
    [
        message(HAIKU, answer_text().replace("STALE_FACT", "MAYBE")),
        message(HAIKU, "not json"),
        message(HAIKU, content=[{"type": "thinking", "thinking": "", "signature": "s"}]),
        message(HAIKU, content="oops"),
        b"<html>gateway page</html>",
        [1, 2],
    ],
    ids=["unknown-label", "not-json", "no-text", "bad-content", "not-a-body", "not-an-object"],
)
async def test_unusable_answer_raises_schema_error(settings, body):
    stub = Stub(body)

    with pytest.raises(ModelSchemaError):
        await call(provider_for(settings(), stub), model=HAIKU)

    assert len(stub.sent) == 1


def error_body(text: str) -> dict:
    return {"type": "error", "error": {"type": "api_error", "message": text}}


@pytest.mark.parametrize(
    ("status", "expected"),
    [(code, ModelPermanentError) for code in (400, 401, 403, 404, 413, 422)]
    + [(code, ModelRetryableError) for code in (408, 409, 429, 500, 502, 503, 504, 529)],
)
async def test_error_mapping(settings, status, expected):
    stub = Stub((status, error_body(f"echo {KEY}")))

    with pytest.raises(expected) as caught:
        await call(provider_for(settings(), stub), model=HAIKU)

    shown = "".join(traceback.format_exception(caught.value)) + repr(caught.value.context)
    assert KEY not in shown
    assert str(status) in str(caught.value)
    assert len(stub.sent) == 1  # retries belong to the RetryPolicy


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout])
async def test_connection_failures_are_retryable(settings, failure):
    stub = Stub(failure(f"Illegal header value {KEY}"))

    with pytest.raises(ModelRetryableError) as caught:
        await call(provider_for(settings(), stub), model=HAIKU)

    assert KEY not in "".join(traceback.format_exception(caught.value))
    assert len(stub.sent) == 1


# --- refusals -----------------------------------------------------------------------------


def fallback_reply() -> dict:
    """Sonnet declines mid-answer; the server's fallback model answers in the same call."""
    hop = {"input_tokens": INPUT, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    switch = {
        "type": "fallback",
        "from": {"model": SONNET},
        "to": {"model": SONNET_FALLBACK},
        "trigger": {"type": "refusal", "category": "cyber"},
    }
    content = [
        {"type": "text", "text": '{"verdicts": [{"ref": "e'},
        switch,
        {"type": "text", "text": answer_text()},
    ]
    iterations = [
        hop | {"type": "message", "model": None, "output_tokens": 7},
        hop | {"type": "fallback_message", "model": SONNET_FALLBACK, "output_tokens": OUTPUT},
    ]
    usage = {"input_tokens": INPUT, "output_tokens": OUTPUT, "iterations": iterations}
    return message(SONNET_FALLBACK, content=content, usage=usage)


async def test_refusal_then_fallback_recorded(settings):
    """AC1, server-side: every billed hop is counted and the answering model recorded."""
    config = settings(CPA_RECORD_REPLAY="1")
    stub = Stub(fallback_reply())
    req = classify_request("e1")

    result = await call(provider_for(config, stub), model=SONNET, req=req)

    assert result.usage.model == SONNET_FALLBACK
    assert (result.usage.input_tokens, result.usage.output_tokens) == (2 * INPUT, OUTPUT + 7)
    # The unlisted answering model is priced at the requested model's price.
    assert result.usage.cost_usd == pytest.approx(usd(SONNET_PRICE, 2 * INPUT, OUTPUT + 7))
    replayed = await ReplayProvider(config.replay_dir).classify(req, model=SONNET, timeout_s=1)
    assert replayed.usage.model == f"replay of {SONNET_FALLBACK}"
    assert replayed.output == result.output


@pytest.mark.parametrize(
    ("role", "classifier", "verifier"),
    [("verify", SONNET, HAIKU), ("classify", HAIKU, SONNET), ("classify", HAIKU, OPUS)],
)
async def test_refusal_policy_by_capability_not_role(settings, role, classifier, verifier):
    """A model without server fallback gets one retry on the other role's model."""
    config = settings(
        CPA_CLASSIFIER_MODEL=classifier, CPA_VERIFIER_MODEL=verifier, CPA_RECORD_REPLAY="1"
    )
    asked = classifier if role == "classify" else verifier
    other = verifier if role == "classify" else classifier
    stub = Stub(refusal(asked), message(other, answer_text(role, "e1")))
    req = REQUESTS[role]("e1")

    result = await call(provider_for(config, stub), role, asked, req)

    assert [body["model"] for body in stub.bodies] == [asked, other]
    assert ("fallbacks" in stub.bodies[1]) == (other == SONNET)
    assert result.usage.model == other
    # The first attempt has its own ledger row, so only the retry is reported.
    assert (result.usage.input_tokens, result.usage.output_tokens) == (INPUT, OUTPUT)
    assert result.request_hash == request_hash(role, asked, req.payload)
    replayed = await getattr(ReplayProvider(config.replay_dir), role)(req, model=asked, timeout_s=1)
    assert replayed.usage.model == f"replay of {other}"


@pytest.mark.parametrize(
    ("asked", "other"),
    [(HAIKU, HAIKU), (SONNET, HAIKU), (HAIKU, "claude-unpriced")],
    ids=["same-model", "server-fallback-already-refused", "unpriced-other-model"],
)
async def test_refusal_without_retry_raises(settings, asked, other):
    config = settings(CPA_CLASSIFIER_MODEL=asked, CPA_VERIFIER_MODEL=other)
    stub = Stub(refusal(asked, "bio"))

    with pytest.raises(ModelRefusal) as caught:
        await call(provider_for(config, stub), model=asked)

    assert caught.value.category == "bio"
    assert caught.value.context["usage"].cost_usd > 0
    assert len(stub.sent) == 1


@pytest.mark.parametrize("category", [None, "cyber"])
async def test_refusal_surviving_the_retry_reports_the_retry_only(settings, category):
    config = settings(CPA_CLASSIFIER_MODEL=HAIKU, CPA_VERIFIER_MODEL=SONNET)
    stub = Stub(refusal(HAIKU), refusal(SONNET, category))

    with pytest.raises(ModelRefusal) as caught:
        await call(provider_for(config, stub), model=HAIKU)

    assert caught.value.category == category
    usage = caught.value.context["usage"]
    assert (usage.model, usage.input_tokens) == (SONNET, INPUT)
    assert usage.cost_usd == pytest.approx(usd(SONNET_PRICE))


async def test_failed_retry_keeps_the_reservation(settings, db, audit, job_id):
    """The retry may have been billed, so its own row keeps its estimate."""
    config = settings(
        CPA_CLASSIFIER_MODEL=HAIKU, CPA_VERIFIER_MODEL=SONNET, CPA_MAX_RUN_COST_USD="2"
    )
    stub = Stub(refusal(HAIKU), (529, error_body("overloaded")))
    provider = MeteredProvider(provider_for(config, stub), db, audit, config)
    req = classify_request("e1", run_id=job_id)

    with pytest.raises(ModelRetryableError):
        await call(provider, model=HAIKU, req=req)

    first, retry = await ledger(db)
    assert (first["outcome"], first["model"]) == ("refusal", HAIKU)
    assert first["cost_usd"] == pytest.approx(usd(HAIKU_PRICE))
    assert (retry["outcome"], retry["model"]) == ("retryable_error", SONNET)
    assert (retry["dispatched"], retry["input_tokens"]) == (1, 0)
    assert retry["cost_usd"] == pytest.approx(expected_estimate(req, SONNET))


# --- dispatch states (ADR-025) -------------------------------------------------------------


def watching(db, *replies):
    """A stub that records the ledger as it stands while each request is being sent."""
    stub, seen = Stub(*replies), []

    async def handler(request):
        seen.append(await ledger(db))
        return stub(request)

    egress = EgressClient(DEFAULT_ALLOWED_HOSTS, transport=httpx.MockTransport(handler))
    return stub, seen, egress


def metered(config, egress, db, audit) -> MeteredProvider:
    inner = AnthropicProvider.from_settings(config, egress=egress, audit=audit)
    return MeteredProvider(inner, db, audit, config)


def states(rows) -> list[tuple]:
    return [(row["model"], row["outcome"], row["dispatched"]) for row in rows]


async def test_dispatched_flag_set_before_send(settings, db, audit, job_id):
    config = settings(CPA_MAX_RUN_COST_USD="2")
    _, seen, egress = watching(db, message(HAIKU))
    provider = metered(config, egress, db, audit)

    await call(provider, model=HAIKU, req=classify_request("e1", run_id=job_id))

    assert AnthropicProvider.marks_dispatch is True
    assert states(seen[0]) == [(HAIKU, "reserved", 1)]
    assert states(await ledger(db)) == [(HAIKU, "ok", 1)]


async def test_refusal_retry_gets_its_own_dispatched_row(settings, db, audit, job_id):
    config = settings(
        CPA_CLASSIFIER_MODEL=HAIKU, CPA_VERIFIER_MODEL=SONNET, CPA_MAX_RUN_COST_USD="2"
    )
    _, seen, egress = watching(db, refusal(HAIKU), message(SONNET))
    provider = metered(config, egress, db, audit)

    result = await call(provider, model=HAIKU, req=classify_request("e1", run_id=job_id))

    assert states(seen[0]) == [(HAIKU, "reserved", 1)]
    assert states(seen[1]) == [(HAIKU, "refusal", 1), (SONNET, "reserved", 1)]
    first, retry = await ledger(db)
    assert states([first, retry]) == [(HAIKU, "refusal", 1), (SONNET, "ok", 1)]
    # Each attempt is counted once.
    assert first["cost_usd"] == pytest.approx(usd(HAIKU_PRICE))
    assert retry["cost_usd"] == result.usage.cost_usd == pytest.approx(usd(SONNET_PRICE))
    assert (retry["input_tokens"], retry["output_tokens"]) == (INPUT, OUTPUT)


async def test_retry_not_admitted_is_not_sent(settings, db, audit, job_id):
    """Room for the Haiku call, none for two Sonnet attempts."""
    config = settings(
        CPA_CLASSIFIER_MODEL=HAIKU, CPA_VERIFIER_MODEL=SONNET, CPA_MAX_RUN_COST_USD="0.05"
    )
    stub, _, egress = watching(db, refusal(HAIKU))
    provider = metered(config, egress, db, audit)

    with pytest.raises(BudgetExceeded):
        await call(provider, model=HAIKU, req=classify_request("e1", run_id=job_id))

    assert len(stub.sent) == 1
    first, retry = await ledger(db)
    assert (first["outcome"], first["cost_usd"]) == ("refusal", pytest.approx(usd(HAIKU_PRICE)))
    assert (retry["outcome"], retry["cost_usd"]) == ("budget_exceeded", 0)


async def test_nothing_sent_when_the_reservation_is_lost(settings, db, audit, job_id, monkeypatch):
    async def lost(self, ledger_call):
        raise ModelPermanentError("model call reservation is no longer held")

    monkeypatch.setattr(BudgetGuard, "mark_sent", lost)
    config = settings()
    stub, _, egress = watching(db, message(HAIKU))
    provider = metered(config, egress, db, audit)

    with pytest.raises(ModelPermanentError, match="no longer held"):
        await call(provider, model=HAIKU, req=classify_request("e1", run_id=job_id))

    assert stub.sent == []


async def test_failure_before_send_releases_the_reservation(
    settings, db, audit, job_id, monkeypatch
):
    def broken(*args, **kwargs):
        raise RuntimeError("cannot build the request")

    monkeypatch.setattr("contextproof_agent.model.anthropic_provider.request_params", broken)
    config = settings()
    stub, _, egress = watching(db)
    provider = metered(config, egress, db, audit)

    with pytest.raises(RuntimeError):
        await call(provider, model=HAIKU, req=classify_request("e1", run_id=job_id))

    (row,) = await ledger(db)
    assert (row["dispatched"], row["cost_usd"]) == (0, 0)
    assert stub.sent == []


# --- stop reason and effort ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("stop", "expected"), [("max_tokens", ModelOutputTruncated), ("refusal", ModelRefusal)]
)
@pytest.mark.parametrize("text", ["not json", None], ids=["invalid-text", "valid-text"])
async def test_stop_reason_checked_before_validation(settings, stop, expected, text):
    config = settings(CPA_VERIFIER_MODEL=HAIKU)
    stub = Stub(message(HAIKU, text, stop=stop))

    with pytest.raises(expected):
        await call(provider_for(config, stub), model=HAIKU)


async def test_max_tokens_without_text_block_is_truncated(settings):
    thinking = [{"type": "thinking", "thinking": "", "signature": "s"}]
    stub = Stub(message(HAIKU, content=thinking, stop="max_tokens"))

    with pytest.raises(ModelOutputTruncated):
        await call(provider_for(settings(), stub), model=HAIKU)


async def test_effort_sent_from_settings(settings):
    config = settings(
        CPA_CLASSIFIER_MODEL=HAIKU,
        CPA_VERIFIER_MODEL=SONNET,
        CPA_CLASSIFIER_EFFORT="medium",
        CPA_VERIFIER_EFFORT="high",
    )
    stub = Stub(refusal(HAIKU), message(SONNET), message(SONNET, answer_text("verify", "e1")))
    provider = provider_for(config, stub)

    await call(provider, "classify", HAIKU)
    await call(provider, "verify", SONNET)

    # The effort belongs to the role, also on the refusal retry.
    assert [body["output_config"]["effort"] for body in stub.bodies] == ["medium", "medium", "high"]


@pytest.mark.parametrize("variable", ["CPA_CLASSIFIER_EFFORT", "CPA_VERIFIER_EFFORT"])
def test_unsupported_effort_is_a_config_error(settings, variable):
    with pytest.raises(ConfigError, match=variable):
        settings(**{variable: "max"})


# --- record mode ---------------------------------------------------------------------------


@pytest.mark.parametrize("reply", [message(HAIKU), message(HAIKU, "{", stop="max_tokens")])
async def test_fixture_write_failure_returns_result_and_audits(settings, tmp_path, reply):
    """A paid answer is never lost to a recording problem."""
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("")
    config = settings(CPA_RECORD_REPLAY="1", CPA_REPLAY_DIR=str(blocker))
    audit = Events()
    provider = provider_for(config, Stub(reply), audit=audit)
    req = classify_request("e1")

    if reply["stop_reason"] == "max_tokens":
        with pytest.raises(ModelOutputTruncated):
            await call(provider, model=HAIKU, req=req)
    else:
        result = await call(provider, model=HAIKU, req=req)
        assert result.output.verdicts and result.usage.cost_usd > 0

    ((actor, kind, payload, run_id),) = audit.rows
    assert (actor, kind, run_id) == ("model", "replay.fixture_write_failed", req.meta.run_id)
    assert payload["role"] == "classify"
    assert payload["request_hash"] == request_hash("classify", HAIKU, req.payload)
    assert str(blocker) not in json.dumps(payload)


@pytest.mark.parametrize("role", ["classify", "verify"])
async def test_record_mode_writes_loadable_fixture(settings, role):
    config = settings(CPA_RECORD_REPLAY="1")
    stub = Stub(message(HAIKU, answer_text(role, "e1")))
    req = REQUESTS[role]("e1")

    live = await call(provider_for(config, stub), role, HAIKU, req)

    path = config.replay_dir / role / f"{live.request_hash}.json"
    stored = path.read_text()
    assert json.loads(stored)["request"] == req.payload.model_dump(mode="json")
    assert KEY not in stored and req.meta.run_id not in stored
    replayed = await getattr(ReplayProvider(config.replay_dir), role)(req, model=HAIKU, timeout_s=1)
    assert replayed.output == live.output


async def test_record_mode_writes_truncation_marker(settings):
    config = settings(CPA_RECORD_REPLAY="1")
    stub = Stub(message(HAIKU, "{", stop="max_tokens"))
    req = classify_request("e1", "e2")

    with pytest.raises(ModelOutputTruncated):
        await call(provider_for(config, stub), model=HAIKU, req=req)

    with pytest.raises(ModelOutputTruncated):
        await ReplayProvider(config.replay_dir).classify(req, model=HAIKU, timeout_s=1)


@pytest.mark.parametrize(
    ("record", "reply"),
    [("0", message(HAIKU)), ("1", message(HAIKU, "not json")), ("1", refusal(HAIKU))],
    ids=["record-off", "schema-error", "refusal"],
)
async def test_nothing_else_is_recorded(settings, record, reply):
    config = settings(CPA_RECORD_REPLAY=record, CPA_VERIFIER_MODEL=HAIKU)
    provider = provider_for(config, Stub(reply))

    with contextlib.suppress(ModelSchemaError, ModelRefusal):
        await call(provider, model=HAIKU)

    assert not config.replay_dir.exists()


# --- through the metered provider ----------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "error", "outcome"),
    [
        (message(HAIKU), None, "ok"),
        (message(HAIKU, "{", stop="max_tokens"), ModelOutputTruncated, "truncated"),
        (message(HAIKU, "no"), ModelSchemaError, "schema_error"),
        (refusal(HAIKU), ModelRefusal, "refusal"),
    ],
)
async def test_billed_calls_are_recorded_at_their_cost(
    settings, db, audit, job_id, reply, error, outcome
):
    config = settings(CPA_VERIFIER_MODEL=HAIKU)
    provider = MeteredProvider(provider_for(config, Stub(reply)), db, audit, config)
    req = classify_request("e1", run_id=job_id)

    if error:
        with pytest.raises(error):
            await call(provider, model=HAIKU, req=req)
    else:
        await call(provider, model=HAIKU, req=req)

    (row,) = await ledger(db)
    assert (row["outcome"], row["provider"], row["model"]) == (outcome, "anthropic", HAIKU)
    assert (row["input_tokens"], row["output_tokens"]) == (INPUT, OUTPUT)
    assert row["cost_usd"] == pytest.approx(usd(HAIKU_PRICE))


@pytest.mark.parametrize(
    "usage",
    [
        {"input_tokens": -1, "output_tokens": 5},
        {"input_tokens": 5, "output_tokens": "many"},
        {"input_tokens": 5},
        {"input_tokens": 5, "output_tokens": 2, "iterations": [{"input_tokens": 1.5}]},
        {"input_tokens": 5, "output_tokens": 2, "iterations": ["junk"]},
        None,
    ],
)
async def test_invalid_usage_becomes_the_estimate(settings, db, audit, job_id, usage):
    config = settings()
    stub = Stub(message(HAIKU, usage=usage))
    provider = MeteredProvider(provider_for(config, stub), db, audit, config)
    req = classify_request("e1", run_id=job_id)

    result = await call(provider, model=HAIKU, req=req)

    assert result.usage.cost_usd == pytest.approx(expected_estimate(req, HAIKU))
    assert min(result.usage.input_tokens, result.usage.output_tokens) >= 0
    assert [event for event in audit.events if event.type == "model.usage_invalid"]


async def test_answering_model_that_is_not_a_model_id_is_replaced(settings):
    stub = Stub(message("bad model\n`x`"))

    result = await call(provider_for(settings(), stub), model=HAIKU)

    assert result.usage.model == HAIKU
