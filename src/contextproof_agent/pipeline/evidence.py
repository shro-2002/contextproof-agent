"""EVIDENCE. WP-01 stub: no checks, every base entry is evaluated; owner WP-04."""

from contextproof_agent.domain.models import EvidenceBundle, ExtractOutput
from contextproof_agent.runtime.stages import RunContext

name = "EVIDENCE"


async def run(ctx: RunContext) -> EvidenceBundle:
    extract = ctx.output("EXTRACTING", ExtractOutput)
    return EvidenceBundle(
        evidence=(),
        evaluated_entry_ids=tuple(entry.entry_id for entry in extract.base_entries),
        capped_count=0,
        deterministic_flags={},
    )
