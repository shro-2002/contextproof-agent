"""EVIDENCE: deterministic facts at the merge base and head, under the entry cap."""

import asyncio

from contextproof_agent.analysis.evidence import collect_evidence
from contextproof_agent.analysis.instructions import (
    discover_instruction_files,
    extract_entries,
    new_head_entries,
)
from contextproof_agent.domain.models import EvidenceBundle, ExtractOutput, Snapshot
from contextproof_agent.runtime.stages import RunContext

name = "EVIDENCE"


def _count_too_long(snapshot: Snapshot, extract: ExtractOutput) -> int:
    """Merge-base entries over 2,000 characters; only an incomplete file can hold one."""
    paths = discover_instruction_files(extract.incomplete_files)
    texts = snapshot.instruction_files_base
    return sum(len(extract_entries(p, texts[p]).too_long) for p in paths if p in texts)


async def run(ctx: RunContext) -> EvidenceBundle:
    snapshot = ctx.output("SNAPSHOTTING", Snapshot)
    extract = ctx.output("EXTRACTING", ExtractOutput)
    # Both sides of a rename count: the old path was modified too.
    modified = {p for c in snapshot.changed_files for p in (c.path, c.previous_path) if p}
    bundle = await collect_evidence(
        snapshot,
        extract.base_entries,
        ctx.forge,
        max_entries=ctx.settings.max_entries_per_run,
        head_entries=new_head_entries(extract.base_entries, extract.head_entries, modified),
    )
    too_long = await asyncio.to_thread(_count_too_long, snapshot, extract)
    bundle = bundle.model_copy(update={"capped_count": bundle.capped_count + too_long})
    summary = {
        "count": len(bundle.evidence),
        "changed_count": sum(row.changed for row in bundle.evidence),
        "evaluated_entries": len(bundle.evaluated_entry_ids),
        "capped_entries": bundle.capped_count,
    }
    await ctx.audit.append("system", "evidence.collected", summary, ctx.run_id)
    return bundle
