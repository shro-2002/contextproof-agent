"""CLASSIFYING: one model call per batch, with halving, degrade and post-processing.

MPI sections 5.1 and 7, AGENT_STATE_MACHINE sections 4.2 and 5. `ModelRetryableError` and
cancellation propagate: the worker retries or halts.
"""

import math

from contextproof_agent.domain.errors import (
    BudgetExceeded,
    ModelError,
    ModelOutputTruncated,
    ModelPermanentError,
    ModelRefusal,
    ModelSchemaError,
    ReplayMiss,
)
from contextproof_agent.domain.models import (
    ClassifyStageOutput,
    EvidenceBundle,
    EvidenceKind,
    ExtractOutput,
    Label,
    ModelUsage,
    Snapshot,
    Verdict,
)
from contextproof_agent.model.prompts import (
    NONCE_BYTES,
    build_classify_requests,
    entry_for_model,
    new_meta,
    render_envelope,
)
from contextproof_agent.model.provider import ClassifyRequest, ClassifyResult, ModelVerdict
from contextproof_agent.model.replay_provider import request_hash
from contextproof_agent.runtime.stages import RunContext

__all__ = ["MODEL_TIMEOUT_S", "NONCE_BYTES", "entry_for_model", "name", "needs_model", "run"]

name = "CLASSIFYING"
MODEL_TIMEOUT_S = 120
MAX_RATIONALE_CHARS = 400
MAX_STALE_TOKENS = 12
MAX_STALE_TOKEN_CHARS = 200
REPLAY_LABEL_PREFIX = "replay of "
# A single entry that still truncates, or a ref the model left out (MPI section 7).
UNANSWERED_REASON = "SCHEMA_INVALID"
# Failures that leave the stage unable to produce verdicts (ASM section 4.2).
DEGRADE_REASONS: tuple[tuple[type[ModelError], str], ...] = (
    (BudgetExceeded, "BUDGET_EXCEEDED"),
    (ModelRefusal, "MODEL_REFUSED"),
    (ModelSchemaError, "SCHEMA_INVALID"),
    (ReplayMiss, "MODEL_UNAVAILABLE"),
    (ModelPermanentError, "MODEL_UNAVAILABLE"),
)
DEGRADING_ERRORS = tuple(kind for kind, _ in DEGRADE_REASONS)

Answer = tuple[ClassifyRequest, ClassifyResult]


def needs_model(bundle: EvidenceBundle) -> bool:
    """ASM section 4.1: some evaluated entry has changed evidence or a touched token."""
    evaluated = set(bundle.evaluated_entry_ids)
    return any(
        row.changed
        or (row.kind == EvidenceKind.FILE_TOUCHED and row.head_value.startswith("touched"))
        for row in bundle.evidence
        if row.entry_id in evaluated
    )


def _finite(value: object) -> object:
    """The audit log rejects NaN and infinity, so they are recorded as what they were."""
    if isinstance(value, float) and not math.isfinite(value):
        return f"non-finite:{value}"
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_finite(item) for item in value]
    return value


async def _audit(ctx: RunContext, kind: str, payload: dict) -> None:
    """Every audit event of this stage: model output never gets to fail the append."""
    await ctx.audit.append("model", kind, _finite(payload), ctx.run_id)


async def _send(ctx: RunContext, request: ClassifyRequest) -> ClassifyResult:
    """One audited call, cancellable by the kill switch."""
    model = ctx.settings.classifier_model
    req_hash = request_hash("classify", model, request.payload)
    sent = {
        "role": "classify",
        "provider": ctx.classifier.name,
        "model": model,
        "request_hash": req_hash,
        "entry_refs": [entry.ref for entry in request.payload.entries],
        "prompt_chars": len(render_envelope(request)),
        "payload": request.payload.model_dump(mode="json"),
    }
    await _audit(ctx, "model.request", sent)
    call = ctx.classifier.classify(request, model=model, timeout_s=MODEL_TIMEOUT_S)
    try:
        result = await ctx.inflight.run("model", call, label="classify")
    except ModelError as err:
        await _audit_response(ctx, req_hash, err.code, None)
        raise
    await _audit_response(ctx, req_hash, "ok", result)
    return result


async def _audit_response(
    ctx: RunContext, req_hash: str, outcome: str, result: ClassifyResult | None
) -> None:
    """The full parsed output is kept, so anything post-processing drops stays on record."""
    answered = result.usage.model.removeprefix(REPLAY_LABEL_PREFIX) if result else None
    payload = {
        "role": "classify",
        "request_hash": req_hash,
        "outcome": outcome,
        "usage": result.usage.model_dump(mode="json") if result else None,
        "fallback_used": bool(result) and answered != ctx.settings.classifier_model,
        "output": result.output.model_dump(mode="json") if result else None,
    }
    await _audit(ctx, "model.response", payload)


async def _send_with_repeat(ctx: RunContext, request: ClassifyRequest) -> ClassifyResult:
    try:
        return await _send(ctx, request)
    except ModelSchemaError:
        return await _send(ctx, request)  # exactly one repeat of the identical request


async def _ask(ctx: RunContext, request: ClassifyRequest, answers: list[Answer]) -> None:
    """Append the answers to `request`, halving it for as long as the output is truncated.

    A single entry that still truncates gets no answer. `answers` keeps what was already
    paid for when a later call fails.
    """
    try:
        result = await _send_with_repeat(ctx, request)
    except ModelOutputTruncated:
        entries = request.payload.entries
        if len(entries) == 1:
            return
        middle = (len(entries) + 1) // 2
        for half in (entries[:middle], entries[middle:]):
            payload = request.payload.model_copy(update={"entries": half})
            part = ClassifyRequest(meta=new_meta(ctx.run_id), payload=payload)
            await _ask(ctx, part, answers)
        return
    answers.append((request, result))


def _confidence(value: float) -> float:
    return 0.0 if math.isnan(value) else min(max(value, 0.0), 1.0)


def _bounded(tokens: list[str]) -> tuple[str, ...]:
    """Bounded, never filtered: the repair builder matches tokens to claims (LLD section 6.1).

    Dropping them all would let a partly stale entry be repaired as if it were complete.
    """
    cut = (token[:MAX_STALE_TOKEN_CHARS] for token in tokens)
    return tuple(dict.fromkeys(cut))[:MAX_STALE_TOKENS]


def _verdict(entry_id: str, answer: ModelVerdict, bundle: EvidenceBundle) -> Verdict:
    # Only the entry's own rows count: another entry's evidence is as missing as an invented id.
    own = {row.evidence_id for row in bundle.evidence if row.entry_id == entry_id}
    missing = any(cited not in own for cited in answer.cited_evidence)
    rationale = answer.rationale
    return Verdict(
        entry_id=entry_id,
        # The cited ids are kept, so fusion can name the reason CITED_EVIDENCE_MISSING.
        label=Label.INSUFFICIENT_EVIDENCE if missing else answer.label,
        confidence=_confidence(answer.confidence),
        cited_evidence=tuple(answer.cited_evidence),
        stale_tokens=_bounded(answer.stale_tokens),
        rationale=None if rationale is None else rationale[:MAX_RATIONALE_CHARS],
        untrusted_instruction_observed=answer.untrusted_instruction_observed,
    )


def _answered(answers: list[Answer]) -> dict[str, ModelVerdict]:
    """First verdict per ref. A ref the request did not ask about is dropped."""
    found: dict[str, ModelVerdict] = {}
    for request, result in answers:
        asked = {entry.ref for entry in request.payload.entries}
        for verdict in result.output.verdicts:
            if verdict.ref in asked:
                found.setdefault(verdict.ref, verdict)
    return found


async def _audit_injection(ctx: RunContext, found: dict[str, ModelVerdict]) -> None:
    flagged = [ref for ref, verdict in found.items() if verdict.untrusted_instruction_observed]
    if flagged:
        await _audit(ctx, "injection.observed", {"entry_refs": flagged})


async def _audit_bounded(
    ctx: RunContext, ids: dict[str, str], kept: dict[str, ModelVerdict]
) -> None:
    for ref, answer in kept.items():
        bounded = _bounded(answer.stale_tokens)
        if bounded == tuple(answer.stale_tokens):
            continue
        change = {"entry_id": ids[ref], "received": len(answer.stale_tokens), "kept": len(bounded)}
        await _audit(ctx, "model.stale_tokens_bounded", change)


def _output(
    bundle: EvidenceBundle,
    ids: dict[str, str],
    usage: tuple[ModelUsage, ...],
    kept: dict[str, ModelVerdict],
    degraded: str | None,
) -> ClassifyStageOutput:
    """An entry without an answer gets a reason, never a made-up verdict (API section 1.0).

    A degraded stage keeps nothing: every entry takes its reason (ASM section 4.2).
    """
    verdicts = tuple(
        _verdict(entry_id, kept[ref], bundle) for ref, entry_id in ids.items() if ref in kept
    )
    reason = degraded or UNANSWERED_REASON
    unclassified = {entry_id: reason for ref, entry_id in ids.items() if ref not in kept}
    return ClassifyStageOutput(
        verdicts=verdicts,
        usage=usage,
        degraded_reason=reason if unclassified else None,
        unclassified=unclassified,
    )


async def run(ctx: RunContext) -> ClassifyStageOutput:
    bundle = ctx.output("EVIDENCE", EvidenceBundle)
    batches = build_classify_requests(
        ctx.output("SNAPSHOTTING", Snapshot),
        ctx.output("EXTRACTING", ExtractOutput).base_entries,
        bundle,
        ctx.settings,
        ctx.run_id,
    )
    ids = {ref: entry_id for _, ref_map in batches for ref, entry_id in ref_map.items()}
    answers: list[Answer] = []
    degraded = None
    try:
        for request, _ in batches:
            await _ask(ctx, request, answers)
    except DEGRADING_ERRORS as err:
        degraded = next(reason for kind, reason in DEGRADE_REASONS if isinstance(err, kind))
    usage = tuple(result.usage for _, result in answers)
    found = _answered(answers)
    await _audit_injection(ctx, found)
    kept = {} if degraded else found
    await _audit_bounded(ctx, ids, kept)
    return _output(bundle, ids, usage, kept, degraded)
