"""SNAPSHOTTING: read the pull request through the forge."""

from contextproof_agent.domain.models import Snapshot
from contextproof_agent.runtime.stages import RunContext

name = "SNAPSHOTTING"


async def run(ctx: RunContext) -> Snapshot:
    return await ctx.forge.snapshot(ctx.trigger, max_diff_chars=ctx.settings.max_diff_chars)
