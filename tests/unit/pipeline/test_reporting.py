"""REPORTING stage over a real gateway, store and fake forge."""

import pytest

from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import AuditWriteError
from contextproof_agent.domain.models import (
    ActionOutcome,
    ActionType,
    ActOutput,
    ClassifyStageOutput,
    Entry,
    EvidenceBundle,
    ExtractOutput,
    FinalVerdict,
    GuardFinding,
    Label,
    PlanOutput,
    PolicyLoadResult,
    Verdict,
    VerifyStageOutput,
)
from contextproof_agent.pipeline import reporting, verify
from contextproof_agent.pipeline.report import compose_comment, compose_statuses
from contextproof_agent.runtime.stages import RunContext
from contextproof_agent.runtime.wiring import build_runtime
from tests.helpers.builders import SECRET, make_snapshot
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider

PR_URL = "local://local/demo-repo/pull/12"
MEMORY = "contextproof/memory"
GUARD = "contextproof/policy-guard"

ENTRY = Entry(
    entry_id="ent_a", file="AGENTS.md", heading_path=(), kind="paragraph",
    text="Run tests with `scripts/test.sh`.", line_start=1, line_end=1, normative=False,
    protected=False, policy_rule_id=None, edited_in_pr=False,
)  # fmt: skip
FINDING = GuardFinding(
    rule_id="SEC-1", entry_id="ent_a", change="deleted", detail="protected rule SEC-1 removed"
)
STALE = FinalVerdict(
    entry_id="ent_a", label=Label.STALE_FACT, source="classifier+verifier",
    reason_code="AGREED", cited_evidence=(), repair=None, needs_human_review=True,
)  # fmt: skip


@pytest.fixture
def runtime(tmp_path):
    settings = load_settings(
        {"GITHUB_WEBHOOK_SECRET": SECRET, "CPA_DB_PATH": str(tmp_path / "r.db")}
    )
    built = build_runtime(settings, forge=FakeForge(make_snapshot()), provider=ScriptedProvider())
    yield built
    built.close()


def extract(**fields) -> ExtractOutput:
    policy = PolicyLoadResult(
        rules=(), valid=True, errors=(), owners=(), block_on_stale=False, source_ref=""
    )
    defaults = {
        "base_entries": (ENTRY,), "head_entries": (ENTRY,), "policy": policy,
        "guard_findings": (), "dangling_rule_ids": (), "policy_file_changed_in_pr": False,
    }  # fmt: skip
    return ExtractOutput(**(defaults | fields))


def plan(**fields) -> PlanOutput:
    defaults = {
        "final_verdicts": (STALE,), "validations": (), "proposals": (),
        "new_file_contents": {}, "verified_repairs": (), "effective_guard_findings": (),
    }  # fmt: skip
    return PlanOutput(**(defaults | fields))


def bundle(**fields) -> EvidenceBundle:
    defaults = {
        "evidence": (), "evaluated_entry_ids": ("ent_a",), "capped_count": 0,
        "deterministic_flags": {},
    }  # fmt: skip
    return EvidenceBundle(**(defaults | fields))


async def unstarted_context(runtime, outputs: dict, snapshot=None) -> RunContext:
    snapshot = snapshot or make_snapshot()
    job_id, _ = await runtime.jobs.create_or_get(snapshot.trigger)
    provider = ScriptedProvider()
    return RunContext(
        run_id=job_id, attempt_no=1, trigger=snapshot.trigger, settings=runtime.settings,
        forge=runtime.forge, classifier=provider, verifier=provider, gateway=runtime.gateway,
        inflight=runtime.inflight, audit=runtime.audit, verifier_independent=True,
        outputs={"SNAPSHOTTING": snapshot} | outputs,
    )  # fmt: skip


async def context(runtime, outputs: dict, snapshot=None) -> RunContext:
    """As the worker leaves it: `run.stage_started` is audited before a stage runs."""
    ctx = await unstarted_context(runtime, outputs, snapshot)
    payload = {"run_id": ctx.run_id, "stage": reporting.name, "attempt_no": ctx.attempt_no}
    await runtime.audit.append("system", "run.stage_started", payload, ctx.run_id)
    return ctx


async def report(runtime, outputs: dict, snapshot=None, **ctx_fields):
    ctx = await context(runtime, outputs, snapshot)
    for name, value in ctx_fields.items():
        setattr(ctx, name, value)
    result = await reporting.run(ctx)
    writes = runtime.forge.writes
    statuses = {
        a["context"]: (a["state"], a["description"]) for n, a in writes if n == "set_status"
    }
    body = next((a["body"] for n, a in writes if n == "upsert_comment"), None)
    return result, statuses, body


def full_outputs(**overrides) -> dict:
    return {
        "EXTRACTING": extract(),
        "EVIDENCE": bundle(),
        "CLASSIFYING": ClassifyStageOutput(verdicts=(), usage=(), degraded_reason=None),
        "VERIFYING": VerifyStageOutput(results=(), usage=(), failed=False),
        "PLANNING": plan(),
        "ACTING": ActOutput(outcomes=()),
    } | overrides


async def test_reporting_executes_comment_and_statuses_via_gateway(runtime):
    opened = ActionOutcome(
        idempotency_key="k", action_type=ActionType.OPEN_PULL_REQUEST, status="executed",
        detail="", forge_ref=PR_URL,
    )  # fmt: skip

    result, statuses, body = await report(
        runtime, full_outputs(ACTING=ActOutput(outcomes=(opened,)))
    )

    assert [name for name, _ in runtime.forge.writes] == [
        "upsert_comment",
        "set_status",
        "set_status",
    ]
    assert [o.status for o in result.outcomes] == ["executed"] * 3
    assert PR_URL in body
    assert "`AGENTS.md`:1" in body
    assert statuses[MEMORY] == ("success", "1 stale entry; repair PR #12 opened")
    assert statuses[GUARD] == ("success", "no protected rule affected")


async def test_footer_anchor_is_the_latest_run_event_at_composition(runtime):
    ctx = await context(runtime, full_outputs())
    latest = await runtime.audit.anchor(ctx.run_id)

    await reporting.run(ctx)

    body = runtime.forge.writes[0][1]["body"]
    assert body.rstrip().endswith(f"audit: `{latest}`")


async def test_run_without_audit_events_posts_nothing(runtime):
    ctx = await unstarted_context(runtime, full_outputs())

    with pytest.raises(AuditWriteError):
        await reporting.run(ctx)

    assert runtime.forge.writes == []


async def test_policy_guard_uses_effective_findings(runtime):
    exempted = full_outputs(EXTRACTING=extract(guard_findings=(FINDING,)))

    _, statuses, body = await report(runtime, exempted)

    assert statuses[GUARD][0] == "success"
    assert "#### Policy guard" not in body


async def test_oversized_change_set_reports_extraction_guard(runtime):
    oversized = make_snapshot().model_copy(update={"changeset_too_large": True})
    outputs = {"EXTRACTING": extract(guard_findings=(FINDING,))}

    _, statuses, body = await report(runtime, outputs, oversized)

    assert statuses[GUARD][0] == "failure"
    assert statuses[MEMORY] == ("error", "change set too large to analyse")
    assert "protected rule SEC-1 removed" in body


async def test_skipped_sets_memory_success_only(runtime):
    empty = make_snapshot().model_copy(
        update={"instruction_files_base": {}, "instruction_files_head": {}}
    )
    outputs = {"EXTRACTING": extract(base_entries=(), head_entries=())}

    result, statuses, body = await report(runtime, outputs, empty)

    assert body is None
    assert statuses == {MEMORY: ("success", "no instruction files")}
    assert len(result.outcomes) == 1


async def test_all_incomplete_input_is_not_skipped(runtime):
    empty = make_snapshot().model_copy(
        update={"instruction_files_base": {}, "instruction_files_head": {}}
    )
    outputs = {
        "EXTRACTING": extract(base_entries=(), head_entries=(), incomplete_files=("AGENTS.md",))
    }

    _, statuses, body = await report(runtime, outputs, empty)

    assert statuses[MEMORY] == ("error", "instruction input too large to analyse: `AGENTS.md`")
    assert body is not None


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        (
            {"CLASSIFYING": ClassifyStageOutput(
                verdicts=(), usage=(), degraded_reason="MODEL_REFUSED")},
            "MODEL_REFUSED",
        ),
        (
            {"VERIFYING": VerifyStageOutput(results=(), usage=(), failed=True)},
            "VERIFIER_UNAVAILABLE",
        ),
    ],
)  # fmt: skip
async def test_degraded_model_stages_are_errors(runtime, overrides, reason):
    _, statuses, _ = await report(runtime, full_outputs(**overrides))

    assert statuses[MEMORY] == ("error", f"model unavailable: {reason}")


async def test_missing_plan_never_reports_success(runtime):
    _, statuses, body = await report(runtime, {"EXTRACTING": extract()})

    assert statuses[MEMORY][0] == "error"
    assert "no stale entries" not in body


async def test_budget_path_without_model_checkpoints(runtime):
    over = STALE.model_copy(
        update={"label": Label.INSUFFICIENT_EVIDENCE, "reason_code": "BUDGET_EXCEEDED"}
    )
    outputs = {
        "EXTRACTING": extract(),
        "EVIDENCE": bundle(),
        "PLANNING": plan(final_verdicts=(over,)),
    }

    _, statuses, _ = await report(runtime, outputs)

    assert statuses[MEMORY] == ("error", "model unavailable: BUDGET_EXCEEDED")


async def test_stage_derives_notes_without_rationale(runtime):
    capped = ENTRY.model_copy(update={"entry_id": "ent_cap", "line_start": 9, "line_end": 9})
    injected = Verdict(
        entry_id="ent_a", label=Label.VALID, confidence=0.9, cited_evidence=(), stale_tokens=(),
        rationale="ZZ-LEAK", untrusted_instruction_observed=True,
    )  # fmt: skip
    outputs = full_outputs(
        EXTRACTING=extract(base_entries=(ENTRY, capped), policy_file_changed_in_pr=True),
        EVIDENCE=bundle(capped_count=1),
        CLASSIFYING=ClassifyStageOutput(verdicts=(injected,), usage=(), degraded_reason=None),
    )

    _, _, body = await report(
        runtime, outputs, existing_repair_pr=PR_URL, verifier_independent=False
    )

    assert "ZZ-LEAK" not in body
    for fragment in (
        "ignored embedded instructions in 1 entry",
        "1 entry beyond the entry cap was not evaluated: `AGENTS.md`:9",
        "policy.yml changed in this PR",
        "verifier not independent",
        f"existing repair PR: {PR_URL}",
    ):
        assert fragment in body


class AnsweredByClassifier(ScriptedProvider):
    """The verify call is answered by the classifier's model, as after a refusal retry."""

    def __init__(self, model: str) -> None:
        super().__init__()
        self.model = model

    async def verify(self, req, *, model: str, timeout_s: float):
        return await super().verify(req, model=self.model, timeout_s=timeout_s)


@pytest.mark.parametrize("is_retried", [True, False])
async def test_comment_notes_verifier_not_independent_after_retry(runtime, is_retried):
    flagged = Verdict(
        entry_id="ent_a", label=Label.STALE_FACT, confidence=0.9, cited_evidence=(),
        stale_tokens=(), rationale=None, untrusted_instruction_observed=False,
    )  # fmt: skip
    classified = ClassifyStageOutput(verdicts=(flagged,), usage=(), degraded_reason=None)
    ctx = await context(runtime, full_outputs(CLASSIFYING=classified))
    if is_retried:
        ctx.verifier = AnsweredByClassifier(ctx.settings.classifier_model)
    ctx.outputs["VERIFYING"] = await verify.run(ctx)  # the real WP-19 stage

    view = await reporting.build_view(ctx)

    assert ctx.verifier_independent  # the startup flag alone would miss the retry
    assert ("verifier not independent" in compose_comment(view)) is is_retried


async def test_comment_notes_verifier_not_independent_from_startup_flag(runtime):
    _, _, body = await report(runtime, full_outputs(), verifier_independent=False)

    assert "verifier not independent" in body


async def test_loaded_secret_in_entry_is_redacted_not_blocked(runtime):
    leaky = ENTRY.model_copy(update={"text": f"{'a' * 110} {SECRET} tail"})

    _, _, body = await report(runtime, full_outputs(EXTRACTING=extract(base_entries=(leaky,))))

    assert SECRET[:8] not in body


async def test_mutable_keys_attempt_and_content_scoped(runtime):
    ctx = await context(runtime, full_outputs())
    first = await reporting.build_view(ctx)
    volatile = first.model_copy(update={"run_id": "run_other", "cost_usd": 9.0, "anchor": "f" * 12})
    retried = first.model_copy(update={"attempt_no": 2})
    changed = first.model_copy(update={"changeset_too_large": True})

    key = reporting.comment_proposal(first).idempotency_key

    assert reporting.comment_proposal(volatile).idempotency_key == key
    assert reporting.comment_proposal(retried).idempotency_key != key
    assert reporting.comment_proposal(changed).idempotency_key != key
    memory, policy_guard = (p.idempotency_key for p in compose_statuses(first))
    assert [p.idempotency_key for p in compose_statuses(volatile)] == [memory, policy_guard]
    assert compose_statuses(retried)[0].idempotency_key != memory
    assert compose_statuses(changed)[0].idempotency_key != memory
    assert compose_statuses(changed)[1].idempotency_key == policy_guard
