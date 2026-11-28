"""ACTING: execute the repair proposals through the gateway, in order (ASM section 2)."""

from contextproof_agent.actions.gateway import BRANCH_TAMPERED
from contextproof_agent.actions.reconcile import BRANCH_CONFLICT
from contextproof_agent.domain.errors import BranchTampered
from contextproof_agent.domain.models import ActionOutcome, ActionProposal, ActOutput, PlanOutput
from contextproof_agent.runtime.stages import RunContext

name = "ACTING"
# Outcomes after which the run ends FAILED: the repair branch is not what the agent made.
RUN_ENDING_DETAILS = frozenset({BRANCH_TAMPERED, BRANCH_CONFLICT})


async def _open_repair_pr(ctx: RunContext) -> str | None:
    """LLD section 8: one open repair PR per source PR, whatever its head sha."""
    if ctx.existing_repair_pr:
        return ctx.existing_repair_pr
    prefix = f"contextproof/repair/pr-{ctx.trigger.pr_number}-"
    found = await ctx.forge.find_open_prs_by_head_prefix(ctx.trigger.repo, prefix)
    return found[0] if found else None


async def _skip(ctx: RunContext, proposal: ActionProposal, url: str) -> ActionOutcome:
    outcome = ActionOutcome(
        idempotency_key=proposal.idempotency_key, action_type=proposal.action_type,
        status="skipped_duplicate", detail="EXISTING_REPAIR_PR", forge_ref=url,
    )  # fmt: skip
    payload = outcome.model_dump(mode="json")
    await ctx.audit.append("gateway", "action.outcome", payload, ctx.run_id)
    return outcome


async def run(ctx: RunContext) -> ActOutput:
    proposals = ctx.output("PLANNING", PlanOutput).proposals
    existing = await _open_repair_pr(ctx) if proposals else None
    outcomes = []
    for proposal in proposals:
        if existing:
            outcome = await _skip(ctx, proposal, existing)
        else:
            outcome = await ctx.gateway.execute(ctx.run_id, proposal)
        if outcome.status == "failed" and outcome.detail in RUN_ENDING_DETAILS:
            raise BranchTampered(f"{proposal.action_type}: {outcome.detail}", run_id=ctx.run_id)
        outcomes.append(outcome)
    return ActOutput(outcomes=tuple(outcomes))
