"""EVIDENCE. WP-01 stub: no checks, every base entry is evaluated and reported as touched,
so that the model path runs until WP-04 brings real evidence."""

from contextproof_agent.domain.models import (
    Evidence,
    EvidenceBundle,
    EvidenceKind,
    ExtractOutput,
)
from contextproof_agent.runtime.stages import RunContext

name = "EVIDENCE"


async def run(ctx: RunContext) -> EvidenceBundle:
    extract = ctx.output("EXTRACTING", ExtractOutput)
    rows = tuple(
        Evidence(
            evidence_id=f"E{number}",
            entry_id=entry.entry_id,
            kind=EvidenceKind.FILE_TOUCHED,
            subject=entry.file,
            base_value="",
            head_value="touched:stub",
            changed=True,
            detail="stub evidence",
        )
        for number, entry in enumerate(extract.base_entries, 1)
    )
    return EvidenceBundle(
        evidence=rows,
        evaluated_entry_ids=tuple(entry.entry_id for entry in extract.base_entries),
        capped_count=0,
        deterministic_flags={},
    )
