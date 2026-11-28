"""REPORTING: comment first, then both statuses. WP-01 stub; owner WP-07."""

from contextproof_agent.domain.models import (
    ActionProposal,
    ActionType,
    ActOutput,
    ClassifyStageOutput,
    EvidenceBundle,
    ExtractOutput,
    PlanOutput,
    VerifyStageOutput,
)
from contextproof_agent.pipeline.report import (
    SUMMARY_MARKER,
    ReportInput,
    compose_comment,
    compose_statuses,
)
from contextproof_agent.runtime.stages import RunContext
from contextproof_agent.store.jobs import idempotency_key, trigger_job_key

name = "REPORTING"
BODY_KEY_CHARS = 12


def _comment_proposal(ctx: RunContext, body: str) -> ActionProposal:
    trigger = ctx.trigger
    key = trigger_job_key(trigger)
    without_footer = "\n".join(body.rstrip("\n").splitlines()[:-1])
    return ActionProposal(
        action_type=ActionType.UPSERT_COMMENT,
        idempotency_key=idempotency_key(
            key,
            f"a{ctx.attempt_no}",
            ActionType.UPSERT_COMMENT,
            f"pr:{trigger.pr_number}:summary",
            idempotency_key(without_footer)[:BODY_KEY_CHARS],
        ),
        params={"pr_number": trigger.pr_number, "marker": SUMMARY_MARKER, "body": body},
    )


async def _view(ctx: RunContext) -> ReportInput:
    extract = ctx.output("EXTRACTING", ExtractOutput)
    plan = ctx.output("PLANNING", PlanOutput)
    usage = ctx.output("CLASSIFYING", ClassifyStageOutput).usage
    usage += ctx.output("VERIFYING", VerifyStageOutput).usage
    return ReportInput(
        run_id=ctx.run_id, attempt_no=ctx.attempt_no, trigger=ctx.trigger,
        entries=extract.base_entries, verdicts=plan.final_verdicts,
        evidence=ctx.output("EVIDENCE", EvidenceBundle).evidence,
        outcomes=ctx.output("ACTING", ActOutput).outcomes, guard=plan.effective_guard_findings,
        policy=extract.policy, notes=(), anchor=await ctx.audit.anchor(ctx.run_id),
        models=usage, cost_usd=ctx.cost_usd,
    )  # fmt: skip


async def run(ctx: RunContext) -> ActOutput:
    view = await _view(ctx)
    proposals = [_comment_proposal(ctx, compose_comment(view)), *compose_statuses(view)]
    outcomes = [await ctx.gateway.execute(ctx.run_id, proposal) for proposal in proposals]
    return ActOutput(outcomes=tuple(outcomes))
