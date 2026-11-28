"""CLASSIFYING stage: batching, halving, post-processing, degrade and cancellation."""

import asyncio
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
    ModelPriceUnknown,
    ModelRefusal,
    ModelRetryableError,
    ModelSchemaError,
    ReplayMiss,
)
from contextproof_agent.domain.models import (
    ExtractOutput,
    Label,
    ModelUsage,
    PolicyLoadResult,
)
from contextproof_agent.model.provider import (
    ClassifyOutput,
    ClassifyRequest,
    ClassifyResult,
    ModelVerdict,
)
from contextproof_agent.model.registry import MeteredProvider
from contextproof_agent.model.replay_provider import (
    ReplayProvider,
    request_hash,
    write_replay_fixture,
)
from contextproof_agent.pipeline import classify
from contextproof_agent.runtime.stages import RunContext
from contextproof_agent.store.db import Database
from tests.helpers.builders import make_trigger
from tests.unit.model.support import ledger, new_job
from tests.unit.model.test_prompts import (
    build,
    make_bundle,
    make_entry,
    make_evidence,
    settings,
    snapshot_with,
)

MODEL = "claude-sonnet-5-5"
DEADLINE_S = 5
NO_POLICY = PolicyLoadResult(
    rules=(), valid=True, errors=(), owners=(), block_on_stale=False, source_ref="d" * 40
)


def verdict(ref: str, **overrides: object) -> ModelVerdict:
    fields: dict = {
        "ref": ref,
        "label": Label.VALID,
        "confidence": 0.8,
        "cited_evidence": [],
        "stale_tokens": [],
        "rationale": None,
        "untrusted_instruction_observed": False,
    }
    return ModelVerdict(**(fields | overrides))


def answer_all(request: ClassifyRequest) -> list[ModelVerdict]:
    return [verdict(entry.ref) for entry in request.payload.entries]


class FakeClassifier:
    """Answers each call with the next step; the last step repeats.

    A step is an exception to raise, or a function from the request to its verdicts.
    """

    name = "scripted"
    supports = frozenset({"classify"})

    def __init__(self, *steps: BaseException | Callable) -> None:
        self.steps = steps or (answer_all,)
        self.requests: list[ClassifyRequest] = []

    async def classify(self, req: ClassifyRequest, *, model: str, timeout_s: float):
        step = self.steps[min(len(self.requests), len(self.steps) - 1)]
        self.requests.append(req)
        if isinstance(step, BaseException):
            raise step
        usage = ModelUsage(
            provider=self.name, model=model, input_tokens=10, output_tokens=2, cost_usd=0.0
        )
        output = ClassifyOutput(verdicts=step(req))
        return ClassifyResult(
            output=output, usage=usage, request_hash=request_hash("classify", model, req.payload)
        )

    @property
    def sizes(self) -> list[int]:
        return [len(request.payload.entries) for request in self.requests]


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "classify.db")
    database.migrate()
    yield database
    database.close()


async def never_engaged() -> tuple[bool, int]:
    return False, 0


def context(db, provider, entries, bundle=None, run_id="run_a", config=None) -> RunContext:
    config = config or settings()
    extract = ExtractOutput(
        base_entries=tuple(entries), head_entries=(), policy=NO_POLICY, guard_findings=(),
        dangling_rule_ids=(), policy_file_changed_in_pr=False,
    )  # fmt: skip
    ctx = RunContext(
        run_id=run_id, attempt_no=1, trigger=make_trigger(), settings=config, forge=None,
        classifier=provider, verifier=provider, gateway=None,
        inflight=InFlightRegistry(never_engaged), audit=AuditLog(db), verifier_independent=True,
    )  # fmt: skip
    ctx.outputs = {
        "SNAPSHOTTING": snapshot_with(),
        "EXTRACTING": extract,
        "EVIDENCE": bundle or make_bundle(entries),
    }
    return ctx


def events(ctx: RunContext, kind: str) -> list[dict]:
    return [event.payload for event in ctx.audit.events if event.type == kind]


def entries_(count: int):
    return [make_entry(i) for i in range(1, count + 1)]


async def test_stage_sends_batches_and_maps_refs_to_entry_ids(db):
    entries = entries_(30)
    provider = FakeClassifier()

    output = await classify.run(context(db, provider, entries))

    assert provider.sizes == [12, 12, 6]
    assert [v.entry_id for v in output.verdicts] == [e.entry_id for e in entries]
    assert {v.label for v in output.verdicts} == {Label.VALID}
    assert len(output.usage) == 3
    assert output.degraded_reason is None
    assert output.unclassified == {}


async def test_stage_classifies_only_evaluated_entries(db):
    entries = entries_(3)
    provider = FakeClassifier()

    output = await classify.run(context(db, provider, entries, make_bundle(entries[1:])))

    assert [v.entry_id for v in output.verdicts] == [e.entry_id for e in entries[1:]]
    assert provider.sizes == [2]


async def test_stage_with_nothing_evaluated_makes_no_call(db):
    provider = FakeClassifier()

    output = await classify.run(context(db, provider, [], make_bundle([])))

    assert (output.verdicts, output.usage, output.degraded_reason) == ((), (), None)
    assert provider.requests == []


async def test_truncation_halves_batch(db):
    provider = FakeClassifier(ModelOutputTruncated(), answer_all)

    output = await classify.run(context(db, provider, entries_(12)))

    assert provider.sizes == [12, 6, 6]
    refs = [entry.ref for request in provider.requests[1:] for entry in request.payload.entries]
    assert refs == [f"e{i}" for i in range(1, 13)]
    assert {v.label for v in output.verdicts} == {Label.VALID}
    assert output.degraded_reason is None


async def test_odd_batch_halves_with_the_larger_half_first(db):
    provider = FakeClassifier(ModelOutputTruncated(), answer_all)

    await classify.run(context(db, provider, entries_(5)))

    assert provider.sizes == [5, 3, 2]


async def test_halves_keep_change_facts_and_use_fresh_nonces(db):
    provider = FakeClassifier(ModelOutputTruncated(), answer_all)

    await classify.run(context(db, provider, entries_(4)))

    whole, *halves = provider.requests
    for half in halves:
        assert half.payload.changed_files == whole.payload.changed_files
        assert half.payload.diff_excerpt == whole.payload.diff_excerpt
        assert half.meta.nonce != whole.meta.nonce


async def test_single_entry_truncation_is_unclassified_and_never_resent(db):
    def truncate_second(request):
        refs = [entry.ref for entry in request.payload.entries]
        if "e2" in refs:
            raise ModelOutputTruncated()
        return answer_all(request)

    provider = FakeClassifier(truncate_second)
    entries = entries_(2)

    output = await classify.run(context(db, provider, entries))

    assert provider.sizes == [2, 1, 1]
    assert [v.entry_id for v in output.verdicts] == [entries[0].entry_id]
    assert output.unclassified == {entries[1].entry_id: "SCHEMA_INVALID"}
    assert output.degraded_reason == "SCHEMA_INVALID"


async def test_model_insufficient_evidence_is_a_real_verdict(db):
    answer = verdict("e1", label=Label.INSUFFICIENT_EVIDENCE)
    provider = FakeClassifier(lambda request: [answer])

    output = await classify.run(context(db, provider, entries_(1)))

    assert [v.label for v in output.verdicts] == [Label.INSUFFICIENT_EVIDENCE]
    assert (output.unclassified, output.degraded_reason) == ({}, None)


async def test_long_rationale_truncated_not_error(db):
    long = verdict("e1", rationale="r" * 600, confidence=1.7, label=Label.STALE_FACT)
    provider = FakeClassifier(lambda request: [long])

    output = await classify.run(context(db, provider, entries_(1)))

    (stored,) = output.verdicts
    assert (len(stored.rationale), stored.confidence) == (400, 1.0)


@pytest.mark.parametrize(
    ("sent", "stored"),
    [(-0.5, 0.0), (0.25, 0.25), (float("inf"), 1.0), (float("nan"), 0.0)],
)
async def test_confidence_clamped(db, sent, stored):
    provider = FakeClassifier(lambda request: [verdict("e1", confidence=sent)])

    output = await classify.run(context(db, provider, entries_(1)))

    assert output.verdicts[0].confidence == stored


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
async def test_non_finite_numbers_audited_as_markers(db, value):
    """The audit log rejects non-finite floats; the record says what the model sent."""

    class NonFinite(FakeClassifier):
        async def classify(self, req, *, model, timeout_s):
            result = await super().classify(req, model=model, timeout_s=timeout_s)
            usage = result.usage.model_copy(update={"cost_usd": float(value)})
            return result.model_copy(update={"usage": usage})

    answer = verdict("e1", confidence=float(value))
    ctx = context(db, NonFinite(lambda request: [answer]), entries_(1))

    await classify.run(ctx)

    (response,) = events(ctx, "model.response")
    assert response["output"]["verdicts"][0]["confidence"] == f"non-finite:{value}"
    assert response["usage"]["cost_usd"] == f"non-finite:{value}"


@pytest.mark.parametrize("label", list(Label))
async def test_cited_evidence_of_other_entry_downgraded(db, label):
    entries = entries_(2)
    answers = [
        verdict("e1", label=label, cited_evidence=["E1", "E2"]),
        verdict("e2", label=Label.STALE_FACT, cited_evidence=["E2"]),
    ]

    output = await classify.run(context(db, FakeClassifier(lambda request: answers), entries))

    first, second = output.verdicts
    assert first.label == Label.INSUFFICIENT_EVIDENCE
    assert first.cited_evidence == ("E1", "E2")
    assert second.label == Label.STALE_FACT


async def test_stale_tokens_bounded_not_emptied(db):
    long = "x" * 300
    names = [f"token-{i}" for i in range(13)]
    sent = [long, long, names[0], *names]  # 16 values: duplicates, one too long, too many
    named = verdict("e1", label=Label.STALE_FACT, stale_tokens=sent)
    entries = entries_(1)
    ctx = context(db, FakeClassifier(lambda request: [named]), entries)

    output = await classify.run(ctx)

    assert output.verdicts[0].stale_tokens == ("x" * 200, *names[:11])
    assert events(ctx, "model.stale_tokens_bounded") == [
        {"entry_id": entries[0].entry_id, "received": 16, "kept": 12}
    ]
    (response,) = events(ctx, "model.response")
    assert response["output"]["verdicts"][0]["stale_tokens"] == sent


async def test_ordinary_stale_tokens_pass_through_unchanged(db):
    sent = ["scripts/check1.sh", "not/a/claim", "y" * 200]
    named = verdict("e1", label=Label.STALE_FACT, stale_tokens=sent)
    ctx = context(db, FakeClassifier(lambda request: [named]), entries_(1))

    output = await classify.run(ctx)

    assert output.verdicts[0].stale_tokens == tuple(sent)
    assert events(ctx, "model.stale_tokens_bounded") == []


async def test_long_values_that_collapse_are_deduplicated_and_never_emptied(db):
    sent = ["z" * 201, "z" * 202]
    named = verdict("e1", label=Label.STALE_FACT, stale_tokens=sent)
    ctx = context(db, FakeClassifier(lambda request: [named]), entries_(1))

    output = await classify.run(ctx)

    assert output.verdicts[0].stale_tokens == ("z" * 200,)
    assert len(events(ctx, "model.stale_tokens_bounded")) == 1


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (ReplayMiss("a" * 64), "MODEL_UNAVAILABLE"),
        (ModelPermanentError("bad request"), "MODEL_UNAVAILABLE"),
        (ModelRefusal("policy"), "MODEL_REFUSED"),
        (BudgetExceeded("run budget exceeded", scope="run"), "BUDGET_EXCEEDED"),
        (ModelPriceUnknown("claude-unlisted"), "BUDGET_EXCEEDED"),
    ],
)
async def test_stage_level_failure_degrades_every_entry(db, error, reason):
    entries = entries_(30)
    provider = FakeClassifier(answer_all, error)
    ctx = context(db, provider, entries)

    output = await classify.run(ctx)

    assert output.degraded_reason == reason
    assert output.verdicts == ()
    assert output.unclassified == {e.entry_id: reason for e in entries}
    assert provider.sizes == [12, 12]  # no call after the stage has degraded
    assert len(output.usage) == 1  # the answered batch was still paid for
    assert events(ctx, "model.response")[-1]["outcome"] == error.code


async def test_schema_error_repeated_once_then_succeeds(db):
    provider = FakeClassifier(ModelSchemaError("{}"), answer_all)

    output = await classify.run(context(db, provider, entries_(2)))

    first, second = provider.requests
    assert first == second  # the identical request
    assert output.degraded_reason is None


async def test_schema_error_twice_degrades_schema_invalid(db):
    provider = FakeClassifier(ModelSchemaError("{}"))
    entries = entries_(2)

    output = await classify.run(context(db, provider, entries))

    assert len(provider.requests) == 2
    assert output.degraded_reason == "SCHEMA_INVALID"
    assert output.verdicts == ()
    assert output.unclassified == {e.entry_id: "SCHEMA_INVALID" for e in entries}


@pytest.mark.parametrize(
    "error", [ModelRetryableError("429"), KillSwitchEngaged(), ActionCancelled("model", 1)]
)
async def test_retryable_and_cancellation_errors_propagate(db, error):
    """The worker retries or halts; the stage must not turn these into verdicts."""
    with pytest.raises(type(error)):
        await classify.run(context(db, FakeClassifier(error), entries_(1)))


async def test_kill_cancels_pending_model_call_child(db):
    started, cancelled = asyncio.Event(), asyncio.Event()

    class Hanging:
        name = "scripted"

        async def classify(self, req, *, model, timeout_s):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

    ctx = context(db, Hanging(), entries_(1))
    stage = asyncio.create_task(classify.run(ctx))
    await asyncio.wait_for(started.wait(), DEADLINE_S)

    assert [(call.kind, call.label) for call in ctx.inflight.pending()] == [("model", "classify")]
    assert ctx.inflight.cancel_all(1) == 1

    with pytest.raises(ActionCancelled):
        await asyncio.wait_for(stage, DEADLINE_S)
    assert cancelled.is_set()


async def test_model_request_and_response_audited(db):
    ctx = context(db, FakeClassifier(), entries_(2))

    output = await classify.run(ctx)

    (request,) = events(ctx, "model.request")
    (response,) = events(ctx, "model.response")
    assert set(request) == {
        "role", "provider", "model", "request_hash", "entry_refs", "prompt_chars", "payload"
    }  # fmt: skip
    assert (request["role"], request["provider"], request["model"]) == (
        "classify",
        "scripted",
        MODEL,
    )
    assert request["entry_refs"] == ["e1", "e2"]
    assert request["prompt_chars"] > 0
    assert request["payload"]["entries"][0]["ref"] == "e1"
    assert set(response) == {
        "role", "request_hash", "outcome", "usage", "fallback_used", "output"
    }  # fmt: skip
    assert response["request_hash"] == request["request_hash"]
    assert (response["outcome"], response["fallback_used"]) == ("ok", False)
    assert response["usage"] == output.usage[0].model_dump(mode="json")
    assert {event.actor for event in ctx.audit.events} == {"model"}
    assert {event.run_id for event in ctx.audit.events} == {"run_a"}


@pytest.mark.parametrize(
    ("answered", "fallback"),
    [(f"replay of {MODEL}", False), ("claude-haiku-5-5", True)],
)
async def test_fallback_flag_follows_the_answering_model(db, answered, fallback):
    class Answering(FakeClassifier):
        async def classify(self, req, *, model, timeout_s):
            result = await super().classify(req, model=model, timeout_s=timeout_s)
            usage = result.usage.model_copy(update={"model": answered})
            return result.model_copy(update={"usage": usage})

    ctx = context(db, Answering(), entries_(1))

    await classify.run(ctx)

    assert events(ctx, "model.response")[0]["fallback_used"] is fallback


async def test_injection_observed_audited(db):
    def flag_second(request):
        return [verdict("e1"), verdict("e2", untrusted_instruction_observed=True)]

    ctx = context(db, FakeClassifier(flag_second), entries_(2))

    output = await classify.run(ctx)

    assert events(ctx, "injection.observed") == [{"entry_refs": ["e2"]}]
    assert output.verdicts[1].untrusted_instruction_observed is True


async def test_no_injection_event_when_nothing_observed(db):
    ctx = context(db, FakeClassifier(), entries_(1))

    await classify.run(ctx)

    assert events(ctx, "injection.observed") == []


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"changed": True}, True),
        ({"changed": False}, False),
        ({"kind": "FILE_TOUCHED", "changed": False, "head_value": "touched:modified"}, True),
        ({"kind": "FILE_TOUCHED", "changed": False, "head_value": "untouched"}, False),
    ],
)
def test_no_model_call_when_no_changed_evidence(overrides, expected):
    entry = make_entry(1)
    bundle = make_bundle([entry], [make_evidence(1, entry, **overrides)])

    assert classify.needs_model(bundle) is expected


def test_needs_model_ignores_entries_that_are_not_evaluated():
    kept, edited = make_entry(1), make_entry(2)
    evidence = [make_evidence(1, kept, changed=False), make_evidence(2, edited)]

    assert classify.needs_model(make_bundle([kept], evidence)) is False


def test_entry_for_model_still_importable_for_the_verify_stage():
    entry = make_entry(1)

    sent = classify.entry_for_model("e1", entry)

    assert (sent.ref, sent.text, sent.neighbours, sent.evidence) == ("e1", entry.text, "", ())
    assert (classify.MODEL_TIMEOUT_S, classify.NONCE_BYTES) == (120, 8)


async def test_replay_truncation_marker_halves_with_no_miss(db, tmp_path):
    """WP-16 AC8 through the real stage and the metered replay provider."""
    entries = entries_(12)
    config = settings()
    run_id = await new_job(db)
    ((request, _),) = build(entries, run_id=run_id, config=config)
    halves = (request.payload.entries[:6], request.payload.entries[6:])
    directory = tmp_path / "replay"
    whole_hash = request_hash("classify", MODEL, request.payload)
    write_replay_fixture(
        "classify", whole_hash, request.payload.model_dump(mode="json"), "truncated",
        directory, recorded_model=MODEL,
    )  # fmt: skip
    for half in halves:
        payload = request.payload.model_copy(update={"entries": half})
        recorded = await FakeClassifier().classify(
            ClassifyRequest(meta=request.meta, payload=payload), model=MODEL, timeout_s=1
        )
        write_replay_fixture(
            "classify", recorded.request_hash, payload.model_dump(mode="json"), recorded,
            directory, recorded_model=MODEL,
        )  # fmt: skip
    provider = MeteredProvider(ReplayProvider(directory), db, AuditLog(db), config)

    output = await classify.run(context(db, provider, entries, run_id=run_id, config=config))

    assert output.degraded_reason is None
    assert {v.label for v in output.verdicts} == {Label.VALID}
    outcomes = [row["outcome"] for row in await ledger(db)]
    assert sorted(outcomes) == ["ok", "ok", "truncated"]


async def test_replay_miss_degrades_model_unavailable(db, tmp_path):
    config = settings()
    run_id = await new_job(db)
    provider = MeteredProvider(ReplayProvider(tmp_path / "empty"), db, AuditLog(db), config)
    entries = entries_(13)

    output = await classify.run(context(db, provider, entries, run_id=run_id, config=config))

    assert output.degraded_reason == "MODEL_UNAVAILABLE"
    assert output.verdicts == ()
    assert output.unclassified == {e.entry_id: "MODEL_UNAVAILABLE" for e in entries}
    assert [row["outcome"] for row in await ledger(db)] == ["replay_miss"]


async def test_exhausted_budget_degrades_without_dispatch(db):
    class Priced(FakeClassifier):
        name = "anthropic"

    config = settings(CPA_MAX_RUN_COST_USD="0.01")
    run_id = await new_job(db)
    inner = Priced()
    provider = MeteredProvider(inner, db, AuditLog(db), config)

    output = await classify.run(context(db, provider, entries_(2), run_id=run_id, config=config))

    assert output.degraded_reason == "BUDGET_EXCEEDED"
    assert inner.requests == []
