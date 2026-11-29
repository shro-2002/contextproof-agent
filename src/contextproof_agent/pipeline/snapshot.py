"""SNAPSHOTTING: read the pull request through the forge."""

from contextproof_agent.domain.models import Snapshot
from contextproof_agent.runtime.stages import RunContext

name = "SNAPSHOTTING"


def _taken(snapshot: Snapshot) -> dict:
    """`snapshot.taken` payload (DATA_ARCHITECTURE section 4): counts and paths, no content."""
    trigger = snapshot.trigger
    return {
        "base_sha": trigger.base_sha,
        "merge_base_sha": snapshot.merge_base_sha,
        "head_sha": trigger.head_sha,
        "default_branch_sha": snapshot.default_branch_sha,
        "changed_files": len(snapshot.changed_files),
        "changeset_too_large": snapshot.changeset_too_large,
        "diff_chars": len(snapshot.diff_excerpt),
        "diff_truncated": snapshot.diff_truncated,
        "instruction_files": sorted(
            snapshot.instruction_files_base.keys() | snapshot.instruction_files_head.keys()
        ),
        "skipped_non_regular": snapshot.skipped_non_regular,
        "oversized_files": len(snapshot.oversized_files),
    }


async def run(ctx: RunContext) -> Snapshot:
    snapshot = await ctx.forge.snapshot(ctx.trigger, max_diff_chars=ctx.settings.max_diff_chars)
    await ctx.audit.append("system", "snapshot.taken", _taken(snapshot), ctx.run_id)
    return snapshot
