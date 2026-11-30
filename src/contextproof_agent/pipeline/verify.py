"""VERIFYING: a second model labels the flagged entries without seeing the first answer.

MPI sections 2 and 7, AGENT_STATE_MACHINE sections 4.3 and 5. Fusion compares the labels.
The verifier is a quality control against random classifier error, never a security
boundary. `ModelRetryableError` and cancellation propagate: the worker retries or halts.
"""

from contextproof_agent.config import Settings
from contextproof_agent.domain.errors import (
    ModelError,
    ModelOutputTruncated,
    ModelRetryableError,
    ModelSchemaError,
)
from contextproof_agent.domain.models import (
    ClassifyStageOutput,
    EvidenceBundle,
    ExtractOutput,
    Label,
    ModelUsage,
    Snapshot,
    VerificationResult,
    VerifyStageOutput,
)
from contextproof_agent.model.prompts import (
    MAX_BATCH_ENTRIES,
    build_verify_request,
    new_meta,
    render_envelope,
)
from contextproof_agent.model.provider import ModelVerification, VerifyRequest, VerifyResult
from contextproof_agent.model.replay_provider import request_hash

# `_audit` is reused so both model stages share one rule: non-finite numbers become markers.
from contextproof_agent.pipeline.classify import MODEL_TIMEOUT_S, REPLAY_LABEL_PREFIX, _audit
from contextproof_agent.runtime.stages import RunContext

name = "VERIFYING"
FLAGGED_LABELS = frozenset({Label.STALE_FACT, Label.SUPERSEDED_DECISION, Label.POLICY_CONFLICT})

Answer = tuple[VerifyRequest, VerifyResult]


def _flagged(classified: ClassifyStageOutput, bundle: EvidenceBundle) -> dict[str, Label]:
    """Entry id -> classifier label, for the findings to verify.

    A citation of a row the entry does not own is a missing citation (ruling 2026-11-29):
    such a verdict is no finding, so there is nothing to confirm.
    """
    owned = {(row.entry_id, row.evidence_id) for row in bundle.evidence}
    return {
        verdict.entry_id: verdict.label
        for verdict in classified.verdicts
        if verdict.label in FLAGGED_LABELS
        and owned.issuperset((verdict.entry_id, cited) for cited in verdict.cited_evidence)
    }


def _requests(
    ctx: RunContext, bundle: EvidenceBundle, flagged: dict[str, Label]
) -> list[tuple[VerifyRequest, dict[str, str]]]:
    """Batches of at most 12 flagged entries in evaluated order, each with its ref map."""
    snapshot = ctx.output("SNAPSHOTTING", Snapshot)
    extract = ctx.output("EXTRACTING", ExtractOutput)
    by_id = {entry.entry_id: entry for entry in extract.base_entries}
    entries = [by_id[entry_id] for entry_id in bundle.evaluated_entry_ids if entry_id in flagged]
    secrets = ctx.settings.secret_values()
    return [
        build_verify_request(
            snapshot,
            entries[start : start + MAX_BATCH_ENTRIES],
            bundle,
            ctx.run_id,
            secrets=secrets,
        )
        for start in range(0, len(entries), MAX_BATCH_ENTRIES)
    ]


async def _send(ctx: RunContext, request: VerifyRequest) -> VerifyResult:
    """One audited call, cancellable by the kill switch."""
    model = ctx.settings.verifier_model
    req_hash = request_hash("verify", model, request.payload)
    sent = {
        "role": "verify",
        "provider": ctx.verifier.name,
        "model": model,
        "request_hash": req_hash,
        "entry_refs": [item.ref for item in request.payload.items],
        "prompt_chars": len(render_envelope(request)),
        "payload": request.payload.model_dump(mode="json"),
    }
    await _audit(ctx, "model.request", sent)
    call = ctx.verifier.verify(request, model=model, timeout_s=MODEL_TIMEOUT_S)
    try:
        result = await ctx.inflight.run("model", call, label="verify")
    except ModelError as err:
        await _audit_response(ctx, req_hash, err.code, None)
        raise
    await _audit_response(ctx, req_hash, "ok", result)
    return result


async def _audit_response(
    ctx: RunContext, req_hash: str, outcome: str, result: VerifyResult | None
) -> None:
    """The full parsed output is kept, so every dropped answer stays on record."""
    fallback = bool(result) and _answering_model(result.usage) != ctx.settings.verifier_model
    payload = {
        "role": "verify",
        "request_hash": req_hash,
        "outcome": outcome,
        "usage": result.usage.model_dump(mode="json") if result else None,
        "fallback_used": fallback,
        "output": result.output.model_dump(mode="json") if result else None,
    }
    await _audit(ctx, "model.response", payload)


def _answering_model(usage: ModelUsage) -> str:
    """The model id that answered, whether live or recorded."""
    return usage.model.removeprefix(REPLAY_LABEL_PREFIX)


def _is_independent(
    settings: Settings, classified: tuple[ModelUsage, ...], verified: tuple[ModelUsage, ...]
) -> bool:
    """False if any model serves both roles, whether configured for a role or answering
    in it after a refusal retry or fallback (ADR-025 and its ruling on both stages).
    """
    classifiers = {settings.classifier_model, *map(_answering_model, classified)}
    verifiers = {settings.verifier_model, *map(_answering_model, verified)}
    return classifiers.isdisjoint(verifiers)


async def _send_with_repeat(ctx: RunContext, request: VerifyRequest) -> VerifyResult:
    try:
        return await _send(ctx, request)
    except ModelSchemaError:
        return await _send(ctx, request)  # exactly one repeat of the identical request


async def _ask(ctx: RunContext, request: VerifyRequest, answers: list[Answer]) -> None:
    """Append the answers to `request`, halving it for as long as the output is truncated.

    A single entry that still truncates stays unverified (ASM section 5). `answers` keeps
    what was already paid for when a later call fails.
    """
    try:
        result = await _send_with_repeat(ctx, request)
    except ModelOutputTruncated:
        items = request.payload.items
        if len(items) == 1:
            return
        middle = (len(items) + 1) // 2
        for half in (items[:middle], items[middle:]):
            payload = request.payload.model_copy(update={"items": half})
            part = VerifyRequest(meta=new_meta(ctx.run_id), payload=payload)
            await _ask(ctx, part, answers)
        return
    answers.append((request, result))


def _answered(answers: list[Answer]) -> dict[str, ModelVerification]:
    """First verification per ref. A ref the request did not ask about is dropped."""
    found: dict[str, ModelVerification] = {}
    for request, result in answers:
        asked = {item.ref for item in request.payload.items}
        for verification in result.output.verifications:
            if verification.ref in asked:
                found.setdefault(verification.ref, verification)
    return found


async def _audit_injection(ctx: RunContext, found: dict[str, ModelVerification]) -> None:
    observed = [ref for ref, answer in found.items() if answer.untrusted_instruction_observed]
    if observed:
        await _audit(ctx, "injection.observed", {"entry_refs": observed})


def _results(
    ids: dict[str, str], found: dict[str, ModelVerification], flagged: dict[str, Label]
) -> tuple[VerificationResult, ...]:
    """An entry without an answer gets no result: it was not verified."""
    return tuple(
        VerificationResult(
            entry_id=entry_id,
            verifier_label=found[ref].label,
            agrees=found[ref].label == flagged[entry_id],
        )
        for ref, entry_id in ids.items()
        if ref in found
    )


async def run(ctx: RunContext) -> VerifyStageOutput:
    bundle = ctx.output("EVIDENCE", EvidenceBundle)
    classified = ctx.output("CLASSIFYING", ClassifyStageOutput)
    flagged = _flagged(classified, bundle)
    batches = _requests(ctx, bundle, flagged)
    ids = {ref: entry_id for _, ref_map in batches for ref, entry_id in ref_map.items()}
    answers: list[Answer] = []
    failed = False
    try:
        for request, _ in batches:
            await _ask(ctx, request, answers)
    except ModelRetryableError:
        raise
    except ModelError:
        failed = True  # no verifier, no model-sourced repair (ASM section 4.3)
    found = _answered(answers)
    await _audit_injection(ctx, found)
    usage = tuple(result.usage for _, result in answers)
    return VerifyStageOutput(
        results=() if failed else _results(ids, found, flagged),
        usage=usage,
        failed=failed,
        independent=_is_independent(ctx.settings, classified.usage, usage),
    )
