"""CLASSIFYING. WP-01 stub: one unbatched, unredacted request; owner WP-18.

No real provider may be wired to this stub: it has no redaction, batching or budget guard.
"""

import secrets

from contextproof_agent.domain.models import (
    ClassifyStageOutput,
    Entry,
    EvidenceBundle,
    ExtractOutput,
    Snapshot,
    Verdict,
)
from contextproof_agent.model.provider import (
    ClassifyPayload,
    ClassifyRequest,
    EntryForModel,
    RequestMeta,
)
from contextproof_agent.runtime.stages import RunContext

name = "CLASSIFYING"
MODEL_TIMEOUT_S = 120
NONCE_BYTES = 8


def needs_model(bundle: EvidenceBundle) -> bool:
    return True


def entry_for_model(ref: str, entry: Entry) -> EntryForModel:
    return EntryForModel(
        ref=ref, file=entry.file, heading_path=entry.heading_path, text=entry.text,
        neighbours="", normative=entry.normative, protected=entry.protected, evidence=(),
    )  # fmt: skip


def _request(ctx: RunContext, entries: list[Entry]) -> ClassifyRequest:
    snapshot = ctx.output("SNAPSHOTTING", Snapshot)
    payload = ClassifyPayload(
        entries=tuple(entry_for_model(f"e{i}", entry) for i, entry in enumerate(entries, 1)),
        changed_files=snapshot.changed_files,
        diff_excerpt=snapshot.diff_excerpt,
        diff_truncated=snapshot.diff_truncated,
    )
    meta = RequestMeta(run_id=ctx.run_id, nonce=secrets.token_hex(NONCE_BYTES))
    return ClassifyRequest(meta=meta, payload=payload)


async def run(ctx: RunContext) -> ClassifyStageOutput:
    bundle = ctx.output("EVIDENCE", EvidenceBundle)
    base = ctx.output("EXTRACTING", ExtractOutput).base_entries
    entries = [entry for entry in base if entry.entry_id in bundle.evaluated_entry_ids]
    request = _request(ctx, entries)
    result = await ctx.inflight.run(
        "model",
        ctx.classifier.classify(
            request, model=ctx.settings.classifier_model, timeout_s=MODEL_TIMEOUT_S
        ),
        label="classify",
    )
    ids = {f"e{i}": entry.entry_id for i, entry in enumerate(entries, 1)}
    verdicts = tuple(
        Verdict(entry_id=ids[v.ref], **v.model_dump(exclude={"ref"}))
        for v in result.output.verdicts
        if v.ref in ids
    )
    return ClassifyStageOutput(verdicts=verdicts, usage=(result.usage,), degraded_reason=None)
