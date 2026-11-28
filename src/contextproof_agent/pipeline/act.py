"""ACTING: execute repair proposals through the gateway. WP-01 stub; owner WP-10."""

from contextproof_agent.domain.models import ActOutput, PlanOutput
from contextproof_agent.runtime.stages import RunContext

name = "ACTING"


async def run(ctx: RunContext) -> ActOutput:
    plan = ctx.output("PLANNING", PlanOutput)
    outcomes = [await ctx.gateway.execute(ctx.run_id, proposal) for proposal in plan.proposals]
    return ActOutput(outcomes=tuple(outcomes))
