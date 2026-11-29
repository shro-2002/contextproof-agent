"""Decision fusion (LLD sections 2.1 and 7; AGENT_STATE_MACHINE sections 4.1 to 4.3)."""

import pytest

from contextproof_agent.domain.models import ClassifyStageOutput, Label, VerifyStageOutput
from contextproof_agent.pipeline.fusion import fuse
from tests.unit.pipeline.test_repair import (
    DEMO_AGENTS,
    answer,
    bundle_of,
    demo,
    entry,
    extracted,
    renamed,
    repaired_text,
    rows_of,
    scenario,
    verdict,
)

AGENTS = """- Run `scripts/test.sh` before committing.
- Read `docs/gone.md` first.
- Always run `scripts/test.sh` yourself.
- The deploy tool is `scripts/test.sh`.
- Keep commits small.
"""
POLICY = "rules:\n  - {id: OPS-1, file: AGENTS.md, match: deploy tool}\n"
FRAGMENTS = {
    "path": "before committing",
    "gone": "Read",
    "normative": "Always",
    "protected": "deploy tool",
    "plain": "Keep",
}
S, SD, PC = Label.STALE_FACT, Label.SUPERSEDED_DECISION, Label.POLICY_CONFLICT
V, IE = Label.VALID, Label.INSUFFICIENT_EVIDENCE


async def world():
    return await renamed(AGENTS, policy=POLICY)


def fused(ctx):
    verdicts = fuse(
        extracted(ctx),
        bundle_of(ctx),
        ctx.outputs.get("CLASSIFYING"),
        ctx.outputs.get("VERIFYING"),
    )
    return {v.entry_id: v for v in verdicts}


# which entry, classifier label, verifier label (None: no result) ->
# final label, source, reason, has a repair, needs human review
TABLE = [
    ("path", V, V, V, "classifier_valid", "CLASSIFIER_VALID", False, False),
    ("path", IE, V, IE, "classifier_valid", "AGREED", False, False),
    ("path", S, V, IE, "downgraded", "VERIFIER_DISAGREED", False, False),
    ("path", SD, S, IE, "downgraded", "VERIFIER_DISAGREED", False, False),
    ("protected", S, V, IE, "downgraded", "VERIFIER_DISAGREED", False, False),
    ("protected", S, S, IE, "downgraded", "PROTECTED_ENTRY", False, True),
    ("protected", SD, SD, IE, "downgraded", "PROTECTED_ENTRY", False, True),
    ("protected", S, None, IE, "downgraded", "PROTECTED_ENTRY", False, True),
    ("protected", PC, PC, PC, "classifier+verifier", "AGREED", False, True),
    ("protected", V, None, V, "classifier_valid", "CLASSIFIER_VALID", False, False),
    ("normative", S, S, S, "classifier+verifier", "NORMATIVE_ENTRY", False, True),
    ("path", S, S, S, "classifier+verifier", "AGREED", True, False),
    ("gone", S, S, S, "classifier+verifier", "NO_DETERMINISTIC_REPAIR", False, True),
    ("plain", S, S, S, "classifier+verifier", "NO_DETERMINISTIC_REPAIR", False, True),
    ("path", SD, SD, SD, "classifier+verifier", "AGREED", False, True),
    ("path", PC, PC, PC, "classifier+verifier", "AGREED", False, True),
    # No verifier result: unverified, so no model-sourced finding or repair.
    ("path", S, None, S, "deterministic", "DETERMINISTIC_REPAIR", True, False),
    ("path", PC, None, S, "deterministic", "DETERMINISTIC_REPAIR", True, False),
    ("gone", S, None, IE, "downgraded", "SCHEMA_INVALID", False, False),
    ("normative", S, None, IE, "downgraded", "SCHEMA_INVALID", False, False),
    ("plain", SD, None, IE, "downgraded", "SCHEMA_INVALID", False, False),
]


@pytest.mark.parametrize(
    ("which", "label", "check", "final", "source", "reason", "repaired", "review"), TABLE
)
async def test_fusion_table_exhaustive(
    which, label, check, final, source, reason, repaired, review
):
    ctx = await world()
    target = entry(ctx, FRAGMENTS[which])
    answer(ctx, [verdict(target, label)], verifier={target.entry_id: check})

    got = fused(ctx)[target.entry_id]

    assert (got.label, got.source, got.reason_code) == (final, source, reason)
    assert (got.repair is not None, got.needs_human_review) == (repaired, review)


@pytest.mark.parametrize("label", list(Label))
async def test_cited_evidence_missing_for_unknown_and_foreign_ids(label):
    ctx = await world()
    target, other = entry(ctx, "before committing"), entry(ctx, "Read")
    foreign = rows_of(ctx, other)[0].evidence_id

    for cited in ("E999", foreign):
        answer(ctx, [verdict(target, label, cited_evidence=(cited,))])
        got = fused(ctx)[target.entry_id]

        assert (got.label, got.source, got.reason_code) == (
            IE,
            "downgraded",
            "CITED_EVIDENCE_MISSING",
        )
        assert got.repair is None


async def test_own_citations_are_kept():
    ctx = await world()
    target = entry(ctx, "before committing")
    own = tuple(row.evidence_id for row in rows_of(ctx, target))
    answer(ctx, [verdict(target, cited_evidence=own)])

    got = fused(ctx)[target.entry_id]

    assert (got.reason_code, got.cited_evidence) == ("AGREED", own)


async def test_agreement_is_computed_from_the_labels():
    ctx = await world()
    target = entry(ctx, "before committing")
    answer(ctx, [verdict(target)])
    [result] = ctx.outputs["VERIFYING"].results
    lying = result.model_copy(update={"verifier_label": V, "agrees": True})
    ctx.outputs["VERIFYING"] = VerifyStageOutput(results=(lying,), usage=(), failed=False)

    assert fused(ctx)[target.entry_id].reason_code == "VERIFIER_DISAGREED"


async def test_verify_failed_downgrades_except_deterministic():
    ctx = await world()
    path, gone, protected = (entry(ctx, FRAGMENTS[k]) for k in ("path", "gone", "protected"))
    answer(
        ctx,
        [verdict(path, SD), verdict(gone), verdict(protected)],
        failed=True,
    )

    got = fused(ctx)

    assert got[path.entry_id].reason_code == "DETERMINISTIC_REPAIR"
    assert (got[path.entry_id].label, got[path.entry_id].source) == (S, "deterministic")
    assert got[gone.entry_id].reason_code == "VERIFIER_DISAGREED"
    assert got[gone.entry_id].label == IE
    assert got[protected.entry_id].reason_code == "PROTECTED_ENTRY"
    assert [i for i, v in got.items() if v.repair] == [path.entry_id]


async def test_unclassified_reason_used_and_deterministic_repair_kept():
    ctx = await world()
    path, gone, plain = (entry(ctx, FRAGMENTS[k]) for k in ("path", "gone", "plain"))
    answer(
        ctx,
        [verdict(plain, IE)],
        unclassified={path.entry_id: "SCHEMA_INVALID", gone.entry_id: "MODEL_REFUSED"},
        degraded="SCHEMA_INVALID",
    )

    got = fused(ctx)

    assert got[path.entry_id].reason_code == "DETERMINISTIC_REPAIR"
    assert got[path.entry_id].repair is not None
    assert (got[gone.entry_id].label, got[gone.entry_id].source) == (IE, "downgraded")
    assert got[gone.entry_id].reason_code == "MODEL_REFUSED"
    # A classifier's own "insufficient evidence" is an answer, never a degraded entry.
    assert (got[plain.entry_id].source, got[plain.entry_id].reason_code) == (
        "classifier_valid",
        "AGREED",
    )


async def test_degraded_stage_without_a_list_uses_the_stage_reason():
    ctx = await world()
    ctx.outputs["CLASSIFYING"] = ClassifyStageOutput(
        verdicts=(), usage=(), degraded_reason="BUDGET_EXCEEDED"
    )
    ctx.outputs["VERIFYING"] = VerifyStageOutput(results=(), usage=(), failed=False)

    got = fused(ctx)

    assert got[entry(ctx, "before committing").entry_id].reason_code == "DETERMINISTIC_REPAIR"
    assert got[entry(ctx, "Read").entry_id].reason_code == "BUDGET_EXCEEDED"
    assert got[entry(ctx, "Keep").entry_id].label == IE


async def test_absent_model_outputs_are_an_unavailable_model():
    ctx = await world()

    got = fused(ctx)

    assert got[entry(ctx, "before committing").entry_id].reason_code == "DETERMINISTIC_REPAIR"
    assert got[entry(ctx, "Read").entry_id].reason_code == "MODEL_UNAVAILABLE"


async def test_missing_verdict_is_schema_invalid_without_a_repair():
    ctx = await world()
    path = entry(ctx, "before committing")
    answer(ctx, [])
    kept = tuple(v for v in ctx.outputs["CLASSIFYING"].verdicts if v.entry_id != path.entry_id)
    ctx.outputs["CLASSIFYING"] = ClassifyStageOutput(verdicts=kept, usage=(), degraded_reason=None)

    got = fused(ctx)[path.entry_id]

    assert (got.label, got.reason_code, got.repair) == (IE, "SCHEMA_INVALID", None)


async def test_nothing_changed_is_valid_without_a_model():
    files = {"AGENTS.md": "- Run `scripts/test.sh`.\n", "scripts/test.sh": "x\n"}
    ctx = await scenario(files, files)
    ctx.outputs["CLASSIFYING"] = ClassifyStageOutput(verdicts=(), usage=(), degraded_reason=None)

    [got] = fused(ctx).values()

    assert (got.label, got.source, got.reason_code) == (V, "deterministic", "NO_CHANGED_EVIDENCE")
    assert not got.needs_human_review


async def test_entries_beyond_the_cap_get_no_verdict():
    ctx = await world()
    kept = bundle_of(ctx).evaluated_entry_ids[:2]
    ctx.outputs["EVIDENCE"] = bundle_of(ctx).model_copy(update={"evaluated_entry_ids": kept})
    answer(ctx)

    assert tuple(fused(ctx)) == kept


async def test_incomplete_file_is_never_repaired():
    ctx = await world()
    update = {"incomplete_files": ("AGENTS.md",)}
    ctx.outputs["EXTRACTING"] = extracted(ctx).model_copy(update=update)
    path = entry(ctx, "before committing")
    answer(ctx, [verdict(path)])

    assert fused(ctx)[path.entry_id].reason_code == "REPAIR_INVALID"
    assert fused(ctx)[path.entry_id].repair is None

    answer(ctx, [], unclassified={path.entry_id: "MODEL_UNAVAILABLE"}, degraded="MODEL_UNAVAILABLE")
    assert fused(ctx)[path.entry_id].reason_code == "MODEL_UNAVAILABLE"
    assert fused(ctx)[path.entry_id].repair is None


async def test_incomplete_file_is_never_a_verified_repair():
    ctx = await demo(repaired_text(DEMO_AGENTS))
    update = {"incomplete_files": ("AGENTS.md",)}
    ctx.outputs["EXTRACTING"] = extracted(ctx).model_copy(update=update)
    answer(ctx)

    reasons = {v.reason_code for v in fused(ctx).values()}

    assert "REPAIRED_IN_PR" not in reasons
    assert "EDITED_IN_PR" in reasons


async def test_edited_unprotected_entry_ignores_any_model_verdict():
    ctx = await renamed("- Run `scripts/test.sh`.\n", head_agents="- Run it somehow.\n")
    base = entry(ctx, "Run")
    ctx.outputs["CLASSIFYING"] = ClassifyStageOutput(
        verdicts=(verdict(base),), usage=(), degraded_reason=None
    )

    got = fused(ctx)[base.entry_id]

    assert (got.label, got.source, got.reason_code) == (IE, "not_evaluated", "EDITED_IN_PR")
    assert not got.needs_human_review
