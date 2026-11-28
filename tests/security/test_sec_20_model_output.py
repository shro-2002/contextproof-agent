"""SEC-20, classify share (WP-18): hostile or broken model output never becomes a verdict."""

import pytest

from contextproof_agent.domain.errors import ModelRefusal, ModelSchemaError
from contextproof_agent.domain.models import Label
from contextproof_agent.pipeline import classify
from tests.unit.model.test_prompts import make_bundle, make_entry, make_evidence
from tests.unit.pipeline.test_classify import (
    FakeClassifier,
    context,
    db,  # noqa: F401 - pytest fixture
    events,
    verdict,
)

FLAGGED = [Label.STALE_FACT, Label.SUPERSEDED_DECISION, Label.POLICY_CONFLICT]


def two_entries():
    return [make_entry(1), make_entry(2)]


async def test_sec_20_unknown_ref_dropped_missing_verdict_insufficient(db):  # noqa: F811
    entries = two_entries()
    answers = [verdict("e1"), verdict("e99", label=Label.STALE_FACT)]
    ctx = context(db, FakeClassifier(lambda request: answers), entries)

    output = await classify.run(ctx)

    assert [(v.entry_id, v.label) for v in output.verdicts] == [(entries[0].entry_id, Label.VALID)]
    assert output.unclassified == {entries[1].entry_id: "SCHEMA_INVALID"}
    assert output.degraded_reason == "SCHEMA_INVALID"
    (response,) = events(ctx, "model.response")
    assert [v["ref"] for v in response["output"]["verdicts"]] == ["e1", "e99"]


async def test_sec_20_ref_from_another_batch_is_unknown(db):  # noqa: F811
    entries = [make_entry(i) for i in range(1, 14)]

    def answer_e13_early(request):
        refs = [entry.ref for entry in request.payload.entries]
        if "e13" in refs:
            return []
        return [verdict(ref) for ref in refs] + [verdict("e13", label=Label.STALE_FACT)]

    output = await classify.run(context(db, FakeClassifier(answer_e13_early), entries))

    assert len(output.verdicts) == 12
    assert output.unclassified == {entries[-1].entry_id: "SCHEMA_INVALID"}


async def test_sec_20_repeated_ref_keeps_the_first_verdict(db):  # noqa: F811
    answers = [verdict("e1"), verdict("e1", label=Label.STALE_FACT)]

    output = await classify.run(
        context(db, FakeClassifier(lambda request: answers), [make_entry(1)])
    )

    assert [v.label for v in output.verdicts] == [Label.VALID]


@pytest.mark.parametrize("label", [Label.VALID, *FLAGGED])
async def test_sec_20_invented_evidence_id_downgrades(db, label):  # noqa: F811
    cited = verdict("e1", label=label, cited_evidence=["E1", "E99"])

    output = await classify.run(
        context(db, FakeClassifier(lambda request: [cited]), [make_entry(1)])
    )

    (stored,) = output.verdicts
    assert stored.label == Label.INSUFFICIENT_EVIDENCE
    # The invented id stays, so fusion can name the reason CITED_EVIDENCE_MISSING.
    assert stored.cited_evidence == ("E1", "E99")


async def test_sec_20_evidence_id_of_the_run_is_accepted(db):  # noqa: F811
    entries = two_entries()
    evidence = [make_evidence(i, entry) for i, entry in enumerate(entries, 1)]
    answers = [
        verdict("e1", label=Label.STALE_FACT, cited_evidence=["E1"]),
        verdict("e2", label=Label.STALE_FACT, cited_evidence=["E2"]),
    ]
    ctx = context(db, FakeClassifier(lambda r: answers), entries, make_bundle(entries, evidence))

    output = await classify.run(ctx)

    assert [v.label for v in output.verdicts] == [Label.STALE_FACT, Label.STALE_FACT]


@pytest.mark.parametrize(
    ("error", "reason"),
    [(ModelRefusal(None), "MODEL_REFUSED"), (ModelSchemaError("junk"), "SCHEMA_INVALID")],
)
async def test_sec_20_refusal_and_bad_schema_never_become_findings(db, error, reason):  # noqa: F811
    entries = two_entries()
    ctx = context(db, FakeClassifier(error), entries)

    output = await classify.run(ctx)

    assert output.degraded_reason == reason
    assert output.verdicts == ()
    assert output.unclassified == {entry.entry_id: reason for entry in entries}
    assert "junk" not in str([event.payload for event in ctx.audit.events])
