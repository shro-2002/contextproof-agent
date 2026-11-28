"""VERIFYING. WP-01 stub; owner WP-19."""

import secrets

from contextproof_agent.domain.models import (
    ClassifyStageOutput,
    ExtractOutput,
    Label,
    Snapshot,
    VerificationResult,
    VerifyStageOutput,
)
from contextproof_agent.model.provider import (
    RequestMeta,
    VerifyItem,
    VerifyPayload,
    VerifyRequest,
)
from contextproof_agent.pipeline.classify import MODEL_TIMEOUT_S, NONCE_BYTES, entry_for_model
from contextproof_agent.runtime.stages import RunContext

name = "VERIFYING"
FLAGGED_LABELS = frozenset({Label.STALE_FACT, Label.SUPERSEDED_DECISION, Label.POLICY_CONFLICT})


async def run(ctx: RunContext) -> VerifyStageOutput:
    classified = ctx.output("CLASSIFYING", ClassifyStageOutput)
    flagged = {v.entry_id: v.label for v in classified.verdicts if v.label in FLAGGED_LABELS}
    if not flagged:
        return VerifyStageOutput(results=(), usage=(), failed=False)
    entries = ctx.output("EXTRACTING", ExtractOutput).base_entries
    ids = {f"e{i}": e for i, e in enumerate(entries, 1) if e.entry_id in flagged}
    snapshot = ctx.output("SNAPSHOTTING", Snapshot)
    payload = VerifyPayload(
        items=tuple(VerifyItem(ref=r, entry=entry_for_model(r, e)) for r, e in ids.items()),
        changed_files=snapshot.changed_files,
        diff_excerpt=snapshot.diff_excerpt,
    )
    meta = RequestMeta(run_id=ctx.run_id, nonce=secrets.token_hex(NONCE_BYTES))
    result = await ctx.inflight.run(
        "model",
        ctx.verifier.verify(
            VerifyRequest(meta=meta, payload=payload),
            model=ctx.settings.verifier_model,
            timeout_s=MODEL_TIMEOUT_S,
        ),
        label="verify",
    )
    results = tuple(
        VerificationResult(
            entry_id=ids[v.ref].entry_id,
            verifier_label=v.label,
            agrees=v.label == flagged[ids[v.ref].entry_id],
        )
        for v in result.output.verifications
        if v.ref in ids
    )
    return VerifyStageOutput(results=results, usage=(result.usage,), failed=False)
