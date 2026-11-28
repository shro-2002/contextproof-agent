"""Decision fusion. WP-01 stub: agreement only, never a repair; owner WP-06."""

from typing import Literal

from contextproof_agent.domain.models import (
    ClassifyStageOutput,
    EvidenceBundle,
    ExtractOutput,
    FinalVerdict,
    Label,
    Verdict,
    VerifyStageOutput,
)


def _final(verdict: Verdict, agrees: bool | None) -> FinalVerdict:
    source: Literal["classifier+verifier", "classifier_valid", "downgraded"] = "classifier_valid"
    label, reason = verdict.label, "CLASSIFIER_VALID"
    if agrees:
        source, reason = "classifier+verifier", "NO_DETERMINISTIC_REPAIR"
    elif agrees is False:
        label, source, reason = Label.INSUFFICIENT_EVIDENCE, "downgraded", "VERIFIER_DISAGREED"
    return FinalVerdict(
        entry_id=verdict.entry_id, label=label, source=source, reason_code=reason,
        cited_evidence=verdict.cited_evidence, repair=None,
        needs_human_review=label != Label.VALID,
    )  # fmt: skip


def fuse(
    extract: ExtractOutput,
    bundle: EvidenceBundle,
    classify: ClassifyStageOutput | None,
    verify: VerifyStageOutput | None,
) -> tuple[FinalVerdict, ...]:
    agreement = {r.entry_id: r.agrees for r in verify.results} if verify else {}
    verdicts = classify.verdicts if classify else ()
    return tuple(_final(v, agreement.get(v.entry_id)) for v in verdicts)
