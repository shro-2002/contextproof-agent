"""VERIFYING stage: blind requests, batching, halving, failure and cancellation."""

import asyncio
import json
from collections.abc import Callable

import pytest

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.audit.log import AuditLog
from contextproof_agent.domain.errors import (
    ActionCancelled,
    BudgetExceeded,
    KillSwitchEngaged,
    ModelOutputTruncated,
    ModelPermanentError,
    ModelRefusal,
    ModelRetryableError,
    ModelSchemaError,
    ReplayMiss,
)
from contextproof_agent.domain.models import ClassifyStageOutput, Label, ModelUsage, Verdict
from contextproof_agent.model.provider import (
    ModelVerification,
    VerifyOutput,
    VerifyRequest,
    VerifyResult,
)
from contextproof_agent.model.registry import MeteredProvider
from contextproof_agent.model.replay_provider import ReplayProvider, request_hash
from contextproof_agent.pipeline import verify
from contextproof_agent.runtime.stages import RunContext
from tests.helpers.builders import SECRET
from tests.unit.model.support import ledger, new_job
from tests.unit.model.test_prompts import make_bundle, make_entry, make_evidence, settings
from tests.unit.pipeline.test_classify import (
    context,
    db,  # noqa: F401 - pytest fixture
    entries_,
    events,
    verdict,
)

MODEL = "claude-haiku-5-5"
DEADLINE_S = 5
FLAGGED = (Label.STALE_FACT, Label.SUPERSEDED_DECISION, Label.POLICY_CONFLICT)


def check(ref: str, label: Label = Label.STALE_FACT, injected: bool = False) -> ModelVerification:
    return ModelVerification(ref=ref, label=label, untrusted_instruction_observed=injected)


def refs_of(request: VerifyRequest) -> list[str]:
    return [item.ref for item in request.payload.items]


def agree_all(request: VerifyRequest) -> list[ModelVerification]:
    return [check(ref) for ref in refs_of(request)]


class FakeVerifier:
    """Answers each call with the next step; the last step repeats.

    A step is an exception to raise, or a function from the request to its verifications.
    """

    name = "scripted"
    supports = frozenset({"verify"})

    def __init__(self, *steps: BaseException | Callable) -> None:
        self.steps = steps or (agree_all,)
        self.requests: list[VerifyRequest] = []

    async def verify(self, req: VerifyRequest, *, model: str, timeout_s: float) -> VerifyResult:
        step = self.steps[min(len(self.requests), len(self.steps) - 1)]
        self.requests.append(req)
        if isinstance(step, BaseException):
            raise step
        usage = ModelUsage(
            provider=self.name, model=model, input_tokens=10, output_tokens=2, cost_usd=0.0
        )
        output = VerifyOutput(verifications=step(req))
        req_hash = request_hash("verify", model, req.payload)
        return VerifyResult(output=output, usage=usage, request_hash=req_hash)

    @property
    def sizes(self) -> list[int]:
        return [len(request.payload.items) for request in self.requests]


def stage(db, provider, entries, verdicts=None, **kwargs) -> RunContext:  # noqa: F811
    """A context whose classifier flagged every entry, unless `verdicts` says otherwise."""
    ctx = context(db, provider, entries, **kwargs)
    if verdicts is None:
        verdicts = [flagged(entry) for entry in entries]
    ctx.outputs["CLASSIFYING"] = ClassifyStageOutput(
        verdicts=tuple(verdicts), usage=(), degraded_reason=None
    )
    return ctx


def flagged(entry, label: Label = Label.STALE_FACT, **overrides: object) -> Verdict:
    """A stored classifier verdict for `entry`."""
    fields = verdict("unused", label=label, **overrides).model_dump(exclude={"ref"})
    return Verdict.model_validate(fields | {"entry_id": entry.entry_id})


@pytest.mark.parametrize("label", [Label.VALID, Label.INSUFFICIENT_EVIDENCE, None])
async def test_no_verify_call_when_nothing_flagged(db, label):  # noqa: F811
    entries = entries_(2)
    verdicts = [flagged(entry, label) for entry in entries] if label else []
    provider = FakeVerifier()
    ctx = stage(db, provider, entries, verdicts)

    output = await verify.run(ctx)

    assert (output.results, output.usage, output.failed) == ((), (), False)
    assert provider.requests == []
    assert ctx.audit.events == []


async def test_only_flagged_entries_are_sent(db):  # noqa: F811
    entries = entries_(5)
    labels = [Label.VALID, *FLAGGED, Label.INSUFFICIENT_EVIDENCE]
    verdicts = [flagged(entry, label) for entry, label in zip(entries, labels, strict=True)]
    provider = FakeVerifier()

    output = await verify.run(stage(db, provider, entries, verdicts))

    assert refs_of(provider.requests[0]) == ["e2", "e3", "e4"]
    assert [r.entry_id for r in output.results] == [e.entry_id for e in entries[1:4]]


@pytest.mark.parametrize("answered", list(Label))
async def test_agreement_is_label_equality_computed_in_code(db, answered):  # noqa: F811
    entries = entries_(1)
    provider = FakeVerifier(lambda request: [check("e1", answered)])

    output = await verify.run(stage(db, provider, entries))

    (result,) = output.results
    assert (result.entry_id, result.verifier_label) == (entries[0].entry_id, answered)
    assert result.agrees is (answered == Label.STALE_FACT)


async def test_verify_batches_of_12(db):  # noqa: F811
    entries = entries_(14)
    provider = FakeVerifier()

    output = await verify.run(stage(db, provider, entries))

    assert provider.sizes == [12, 2]
    assert [r.entry_id for r in output.results] == [e.entry_id for e in entries]
    assert (len(output.usage), output.failed) == (2, False)


async def test_verifier_request_has_no_proposed_label(db):  # noqa: F811
    entries = entries_(1)
    answer = flagged(
        entries[0], Label.SUPERSEDED_DECISION, confidence=0.123456,
        cited_evidence=("E1",), stale_tokens=("ZZ-STALE",), rationale="ZZ-RATIONALE",
        untrusted_instruction_observed=True,
    )  # fmt: skip
    provider = FakeVerifier()

    await verify.run(stage(db, provider, entries, [answer]))

    (request,) = provider.requests
    sent = json.dumps(request.payload.model_dump(mode="json"))
    for secret_answer in ("SUPERSEDED_DECISION", "0.123456", "ZZ-STALE", "ZZ-RATIONALE"):
        assert secret_answer not in sent
    for field in ("label", "rationale", "confidence", "stale_tokens", "cited_evidence"):
        assert f'"{field}"' not in sent


async def test_request_is_identical_whatever_the_classifier_answered(db):  # noqa: F811
    entries = entries_(2)
    provider = FakeVerifier()
    first = [flagged(entry) for entry in entries]
    second = [flagged(e, Label.POLICY_CONFLICT, confidence=0.1, rationale="x") for e in entries]

    await verify.run(stage(db, provider, entries, first))
    await verify.run(stage(db, provider, entries, second, run_id="run_b"))

    one, two = provider.requests
    assert one.payload == two.payload
    assert one.meta.nonce != two.meta.nonce


async def test_request_redacts_loaded_secrets(db):  # noqa: F811
    entries = [make_entry(1, f"- Export the token {SECRET} before running.")]
    provider = FakeVerifier()
    ctx = stage(db, provider, entries)

    await verify.run(ctx)

    assert SECRET not in provider.requests[0].payload.model_dump_json()
    assert SECRET not in json.dumps(events(ctx, "model.request"))


@pytest.mark.parametrize("cited", [("E2",), ("E1", "E99")])
async def test_foreign_evidence_citation_is_missing_so_not_verified(db, cited):  # noqa: F811
    entries = entries_(2)
    bundle = make_bundle(entries, [make_evidence(i, e) for i, e in enumerate(entries, 1)])
    verdicts = [
        flagged(entries[0], cited_evidence=cited),
        flagged(entries[1], cited_evidence=("E2",)),
    ]
    provider = FakeVerifier()

    output = await verify.run(stage(db, provider, entries, verdicts, bundle=bundle))

    assert refs_of(provider.requests[0]) == ["e2"]
    assert [r.entry_id for r in output.results] == [entries[1].entry_id]


async def test_verify_results_only_for_requested_refs(db):  # noqa: F811
    entries = entries_(3)
    verdicts = [flagged(entries[0]), flagged(entries[1], Label.VALID), flagged(entries[2])]
    answers = [
        check("e99"),
        check("e2"),  # exists in the run, was not asked
        check("e1", Label.VALID),
        check("e1"),  # a repeated ref keeps the first answer
        check("e3"),
    ]
    ctx = stage(db, FakeVerifier(lambda request: answers), entries, verdicts)

    output = await verify.run(ctx)

    assert [(r.entry_id, r.agrees) for r in output.results] == [
        (entries[0].entry_id, False),
        (entries[2].entry_id, True),
    ]
    (response,) = events(ctx, "model.response")
    assert len(response["output"]["verifications"]) == len(answers)


async def test_ref_from_another_batch_is_unknown(db):  # noqa: F811
    entries = entries_(13)

    def answer_e13_early(request):
        refs = refs_of(request)
        return [] if "e13" in refs else [check(ref) for ref in [*refs, "e13"]]

    output = await verify.run(stage(db, FakeVerifier(answer_e13_early), entries))

    assert [r.entry_id for r in output.results] == [e.entry_id for e in entries[:12]]
    assert output.failed is False


async def test_truncation_halves_batch(db):  # noqa: F811
    provider = FakeVerifier(ModelOutputTruncated(), agree_all)

    output = await verify.run(stage(db, provider, entries_(5)))

    assert provider.sizes == [5, 3, 2]
    whole, *halves = provider.requests
    assert [ref for half in halves for ref in refs_of(half)] == refs_of(whole)
    assert len({request.meta.nonce for request in provider.requests}) == 3
    assert (len(output.results), output.failed) == (5, False)


async def test_single_entry_truncation_leaves_only_that_entry_unverified(db):  # noqa: F811
    def truncate_e2(request):
        if "e2" in refs_of(request):
            raise ModelOutputTruncated()
        return agree_all(request)

    provider = FakeVerifier(truncate_e2)
    entries = entries_(2)

    output = await verify.run(stage(db, provider, entries))

    assert provider.sizes == [2, 1, 1]
    assert [r.entry_id for r in output.results] == [entries[0].entry_id]
    assert output.failed is False


@pytest.mark.parametrize(
    ("error", "calls"),
    [
        (ModelSchemaError("{}"), 2),  # exactly one repeat
        (ModelPermanentError("bad request"), 1),
        (ModelRefusal("policy"), 1),
        (ReplayMiss("a" * 64), 1),
        (BudgetExceeded("run budget exceeded", scope="run"), 1),
    ],
)
async def test_verify_failure_sets_failed(db, error, calls):  # noqa: F811
    provider = FakeVerifier(error)
    ctx = stage(db, provider, entries_(2))

    output = await verify.run(ctx)

    assert (output.results, output.usage, output.failed) == ((), (), True)
    assert len(provider.requests) == calls
    assert [e["outcome"] for e in events(ctx, "model.response")] == [error.code] * calls


async def test_failure_after_an_answered_batch_keeps_only_its_usage(db):  # noqa: F811
    provider = FakeVerifier(agree_all, ModelPermanentError("bad request"))

    output = await verify.run(stage(db, provider, entries_(30)))

    assert provider.sizes == [12, 12]  # no call after the stage has failed
    assert (output.results, len(output.usage), output.failed) == ((), 1, True)


async def test_schema_error_repeated_once_then_succeeds(db):  # noqa: F811
    provider = FakeVerifier(ModelSchemaError("{}"), agree_all)

    output = await verify.run(stage(db, provider, entries_(2)))

    first, second = provider.requests
    assert first == second  # the identical request
    assert (len(output.results), output.failed) == (2, False)


@pytest.mark.parametrize(
    "error", [ModelRetryableError("429"), KillSwitchEngaged(), ActionCancelled("model", 1)]
)
async def test_retryable_and_cancellation_errors_propagate(db, error):  # noqa: F811
    """The worker retries or halts; the stage must not report these as `failed`."""
    with pytest.raises(type(error)):
        await verify.run(stage(db, FakeVerifier(error), entries_(1)))


async def test_kill_cancels_pending_verify_call(db):  # noqa: F811
    started, cancelled = asyncio.Event(), asyncio.Event()

    class Hanging:
        name = "scripted"

        async def verify(self, req, *, model, timeout_s):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

    ctx = stage(db, Hanging(), entries_(1))
    running = asyncio.create_task(verify.run(ctx))
    await asyncio.wait_for(started.wait(), DEADLINE_S)

    assert [(call.kind, call.label) for call in ctx.inflight.pending()] == [("model", "verify")]
    assert ctx.inflight.cancel_all(1) == 1

    with pytest.raises(ActionCancelled):
        await asyncio.wait_for(running, DEADLINE_S)
    assert cancelled.is_set()


async def test_engaged_kill_switch_admits_no_verify_call(db):  # noqa: F811
    async def engaged() -> tuple[bool, int]:
        return True, 1

    provider = FakeVerifier()
    ctx = stage(db, provider, entries_(1))
    ctx.inflight = InFlightRegistry(engaged)

    with pytest.raises(ActionCancelled):
        await verify.run(ctx)

    assert provider.requests == []


async def test_model_request_and_response_audited(db):  # noqa: F811
    ctx = stage(db, FakeVerifier(), entries_(2))

    output = await verify.run(ctx)

    (request,) = events(ctx, "model.request")
    (response,) = events(ctx, "model.response")
    assert set(request) == {
        "role", "provider", "model", "request_hash", "entry_refs", "prompt_chars", "payload"
    }  # fmt: skip
    assert (request["role"], request["provider"], request["model"]) == ("verify", "scripted", MODEL)
    assert request["entry_refs"] == ["e1", "e2"]
    assert request["prompt_chars"] > 0
    assert request["payload"]["items"][0]["ref"] == "e1"
    assert set(response) == {
        "role", "request_hash", "outcome", "usage", "fallback_used", "output"
    }  # fmt: skip
    assert (response["role"], response["outcome"]) == ("verify", "ok")
    assert response["request_hash"] == request["request_hash"]
    assert response["fallback_used"] is False
    assert response["usage"] == output.usage[0].model_dump(mode="json")
    assert {event.actor for event in ctx.audit.events} == {"model"}


@pytest.mark.parametrize(
    ("answered", "fallback"),
    [(f"replay of {MODEL}", False), ("claude-sonnet-5-5", True)],
)
async def test_fallback_flag_follows_the_answering_model(db, answered, fallback):  # noqa: F811
    class Answering(FakeVerifier):
        async def verify(self, req, *, model, timeout_s):
            result = await super().verify(req, model=model, timeout_s=timeout_s)
            usage = result.usage.model_copy(update={"model": answered})
            return result.model_copy(update={"usage": usage})

    ctx = stage(db, Answering(), entries_(1))

    await verify.run(ctx)

    assert events(ctx, "model.response")[0]["fallback_used"] is fallback


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
async def test_non_finite_numbers_audited_as_markers(db, value):  # noqa: F811
    class NonFinite(FakeVerifier):
        async def verify(self, req, *, model, timeout_s):
            result = await super().verify(req, model=model, timeout_s=timeout_s)
            usage = result.usage.model_copy(update={"cost_usd": float(value)})
            return result.model_copy(update={"usage": usage})

    ctx = stage(db, NonFinite(), entries_(1))

    await verify.run(ctx)

    (response,) = events(ctx, "model.response")
    assert response["usage"]["cost_usd"] == f"non-finite:{value}"


async def test_injection_observed_audited_for_requested_refs_only(db):  # noqa: F811
    answers = [check("e1"), check("e2", injected=True), check("e99", injected=True)]
    ctx = stage(db, FakeVerifier(lambda request: answers), entries_(2))

    await verify.run(ctx)

    assert events(ctx, "injection.observed") == [{"entry_refs": ["e2"]}]


async def test_replay_miss_fails_the_stage_without_raising(db, tmp_path):  # noqa: F811
    config = settings()
    run_id = await new_job(db)
    provider = MeteredProvider(ReplayProvider(tmp_path / "empty"), db, AuditLog(db), config)
    ctx = stage(db, provider, entries_(13), run_id=run_id, config=config)

    output = await verify.run(ctx)

    assert (output.results, output.failed) == ((), True)
    assert [row["outcome"] for row in await ledger(db)] == ["replay_miss"]


class AnsweredBy(FakeVerifier):
    """Reports the given answering model for each call in turn; the last one repeats."""

    def __init__(self, *models: str, steps: tuple = ()) -> None:
        super().__init__(*steps)
        self.models = models

    async def verify(self, req, *, model, timeout_s):
        result = await super().verify(req, model=model, timeout_s=timeout_s)
        answered = self.models[min(len(self.requests), len(self.models)) - 1]
        usage = result.usage.model_copy(update={"model": answered})
        return result.model_copy(update={"usage": usage})


@pytest.mark.parametrize(
    ("models", "independent"),
    [
        ((MODEL,), True),
        ((f"replay of {MODEL}",), True),
        (("claude-sonnet-5-5",), False),  # refusal retry or fallback
        (("replay of claude-sonnet-5-5",), False),  # the same, recorded
        ((MODEL, "claude-sonnet-5-5"), False),  # one batch is enough
        (("claude-sonnet-5-5", MODEL), False),
    ],
)
async def test_verify_output_independent_false_after_classifier_answers(
    db,  # noqa: F811
    models,
    independent,
):
    output = await verify.run(stage(db, AnsweredBy(*models), entries_(14)))

    assert output.independent is independent


async def test_failed_stage_still_reports_classifier_answers(db):  # noqa: F811
    failing_second = (agree_all, ModelPermanentError("bad request"))
    provider = AnsweredBy("claude-sonnet-5-5", steps=failing_second)

    output = await verify.run(stage(db, provider, entries_(14)))

    assert (output.failed, output.independent) == (True, False)


@pytest.mark.parametrize("count", [0, 1])
async def test_same_configured_model_is_not_independent(db, count):  # noqa: F811
    config = settings(CPA_VERIFIER_MODEL="claude-sonnet-5-5")
    ctx = stage(db, FakeVerifier(), entries_(count), config=config)

    output = await verify.run(ctx)

    assert output.independent is False


def classified_by(ctx: RunContext, *models: str) -> RunContext:
    """Give the CLASSIFYING checkpoint one usage record per answering model."""
    usage = tuple(
        ModelUsage(provider="scripted", model=m, input_tokens=1, output_tokens=1, cost_usd=0.0)
        for m in models
    )
    checkpoint = ctx.outputs["CLASSIFYING"]
    ctx.outputs["CLASSIFYING"] = checkpoint.model_copy(update={"usage": usage})
    return ctx


@pytest.mark.parametrize(
    ("classify_answers", "verify_answer", "independent"),
    [
        ((MODEL,), MODEL, False),
        (("claude-sonnet-5-5", MODEL), MODEL, False),  # one batch is enough
        (("replay of claude-haiku-5-5",), "claude-opus-5-5", False),  # configured verifier
        (("claude-opus-5-5",), "replay of claude-opus-5-5", False),  # neither is configured
        (("claude-sonnet-5-5",), MODEL, True),
        (("claude-opus-5-5",), MODEL, True),
    ],
)
async def test_independent_false_when_classifier_answered_by_verifier_model(
    db,  # noqa: F811
    classify_answers,
    verify_answer,
    independent,
):
    ctx = classified_by(stage(db, AnsweredBy(verify_answer), entries_(1)), *classify_answers)

    output = await verify.run(ctx)

    assert output.independent is independent
