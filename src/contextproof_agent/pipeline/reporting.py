"""REPORTING: comment first, then the statuses, all through the gateway (LLD section 11).

Reached from ACTING, PLANNING, or directly from EXTRACTING (T4), so every checkpoint after
EXTRACTING may be absent.
"""

from pydantic import BaseModel

from contextproof_agent.domain.models import (
    ActionProposal,
    ActionType,
    ActOutput,
    ClassifyStageOutput,
    EvidenceBundle,
    ExtractOutput,
    FinalVerdict,
    PlanOutput,
    Snapshot,
    VerifyStageOutput,
)  # fmt: skip
from contextproof_agent.pipeline.report import (
    CONTENT_KEY_CHARS,
    SUMMARY_MARKER,
    ReportInput,
    compose_comment,
    compose_statuses,
)
from contextproof_agent.runtime.stages import RunContext
from contextproof_agent.store.jobs import idempotency_key, trigger_job_key

name = "REPORTING"


def comment_proposal(view: ReportInput) -> ActionProposal:
    """Mutable-family key (LLD section 8): the content id ignores the volatile footer line."""
    body = compose_comment(view)
    without_footer = body.rstrip("\n").rsplit("\n", 1)[0]
    number = view.trigger.pr_number
    key = idempotency_key(
        trigger_job_key(view.trigger),
        f"a{view.attempt_no}",
        ActionType.UPSERT_COMMENT,
        f"pr:{number}:summary",
        idempotency_key(without_footer)[:CONTENT_KEY_CHARS],
    )
    params = {"pr_number": number, "marker": SUMMARY_MARKER, "body": body}
    return ActionProposal(action_type=ActionType.UPSERT_COMMENT, idempotency_key=key, params=params)


def _optional[OutputT: BaseModel](
    ctx: RunContext, stage: str, model: type[OutputT]
) -> OutputT | None:
    return ctx.output(stage, model) if stage in ctx.outputs else None


def _model_fields(ctx: RunContext) -> dict:
    """Counts, usage and failure flags only: no verdict text from either model."""
    classify = _optional(ctx, "CLASSIFYING", ClassifyStageOutput)
    verify = _optional(ctx, "VERIFYING", VerifyStageOutput)
    degraded = classify.degraded_reason if classify else None
    if not degraded and verify and verify.failed:
        degraded = "VERIFIER_UNAVAILABLE"
    if not degraded and "PLANNING" not in ctx.outputs:
        degraded = "ANALYSIS_INCOMPLETE"  # never report success without final verdicts
    verdicts = classify.verdicts if classify else ()
    # The startup flag cannot see a refusal retry or fallback; the verify output can (ADR-025).
    is_independent = ctx.verifier_independent and (verify is None or verify.independent)
    return {
        "verifier_independent": is_independent,
        "models": (classify.usage if classify else ()) + (verify.usage if verify else ()),
        "degraded_reason": degraded,
        "ignored_instruction_count": sum(v.untrusted_instruction_observed for v in verdicts),
    }


def _evidence_fields(
    ctx: RunContext, extract: ExtractOutput, verdicts: tuple[FinalVerdict, ...]
) -> dict:
    bundle = _optional(ctx, "EVIDENCE", EvidenceBundle)
    if bundle is None:
        return {"evidence": ()}
    seen = {*bundle.evaluated_entry_ids, *(verdict.entry_id for verdict in verdicts)}
    unseen = tuple(e.entry_id for e in extract.base_entries if e.entry_id not in seen)
    return {
        "evidence": bundle.evidence,
        "deterministic_flags": bundle.deterministic_flags,
        "capped_count": bundle.capped_count,
        "capped_entry_ids": unseen if bundle.capped_count else (),
    }


async def build_view(ctx: RunContext) -> ReportInput:
    snapshot = ctx.output("SNAPSHOTTING", Snapshot)
    extract = ctx.output("EXTRACTING", ExtractOutput)
    plan = _optional(ctx, "PLANNING", PlanOutput)
    acted = _optional(ctx, "ACTING", ActOutput)
    verdicts = plan.final_verdicts if plan else ()
    has_instructions = any(
        (snapshot.instruction_files_base, snapshot.instruction_files_head,
         snapshot.oversized_files, extract.incomplete_files)
    )  # fmt: skip
    return ReportInput(
        run_id=ctx.run_id, attempt_no=ctx.attempt_no, trigger=ctx.trigger,
        entries=extract.base_entries, head_entries=extract.head_entries, verdicts=verdicts,
        validations=plan.validations if plan else (),
        outcomes=acted.outcomes if acted else (),
        guard=plan.effective_guard_findings if plan else extract.guard_findings,
        policy=extract.policy, policy_file_changed_in_pr=extract.policy_file_changed_in_pr,
        dangling_rule_ids=extract.dangling_rule_ids,
        incomplete_files=extract.incomplete_files,
        incomplete_rule_ids=extract.incomplete_rule_ids,
        changeset_too_large=snapshot.changeset_too_large, skipped=not has_instructions,
        existing_repair_pr=ctx.existing_repair_pr,
        cost_usd=ctx.cost_usd, notes=(),
        anchor=await ctx.audit.anchor(ctx.run_id), secrets=ctx.settings.secret_values(),
        **_evidence_fields(ctx, extract, verdicts), **_model_fields(ctx),
    )  # fmt: skip


async def run(ctx: RunContext) -> ActOutput:
    view = await build_view(ctx)
    proposals = compose_statuses(view)
    if not view.skipped:  # SKIPPED sets the memory status only and posts no comment
        proposals.insert(0, comment_proposal(view))
    outcomes = [await ctx.gateway.execute(ctx.run_id, proposal) for proposal in proposals]
    return ActOutput(outcomes=tuple(outcomes))
