"""Decision fusion (LLD sections 2.1 and 7; AGENT_STATE_MACHINE sections 4.1 to 4.3). Pure.

Agreement is computed here from the labels. A model-sourced finding or repair needs a
matching verifier result; without one only the deterministic repair survives.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from contextproof_agent.analysis.evidence import head_fact_failures
from contextproof_agent.domain.models import (
    ClassifyStageOutput,
    Entry,
    EvidenceBundle,
    ExtractOutput,
    FinalVerdict,
    Label,
    Repair,
    RepairValidation,
    Verdict,
    VerifiedRepair,
    VerifyStageOutput,
)
from contextproof_agent.pipeline.classify import needs_model
from contextproof_agent.pipeline.repair import (
    build_substitution_repair,
    deterministic_repair,
    filter_stale_tokens,
    find_verified_repairs,
    rows_by_entry,
)
from contextproof_agent.policy.repair_validator import claim_tokens, validate_repair

# Labels a protected entry can never be repaired under; the rule goes to its owners.
CHANGE_LABELS = frozenset({Label.STALE_FACT, Label.SUPERSEDED_DECISION})
SETTLED_LABELS = {Label.VALID: "CLASSIFIER_VALID", Label.INSUFFICIENT_EVIDENCE: "AGREED"}


@dataclass(frozen=True)
class Decision:
    verdicts: tuple[FinalVerdict, ...]
    validations: tuple[RepairValidation, ...]  # repairs built, and repairs refused
    verified: tuple[VerifiedRepair, ...]
    dropped_tokens: dict[str, list[str]]  # entry id -> model values that are no claim token


def _final(entry_id: str, label: Label, source: str, reason: str, **fields) -> FinalVerdict:
    values = {"cited_evidence": (), "repair": None, "needs_human_review": False} | fields
    return FinalVerdict(entry_id=entry_id, label=label, source=source, reason_code=reason, **values)


def _downgraded(entry: Entry, reason: str, **fields) -> FinalVerdict:
    label = Label.INSUFFICIENT_EVIDENCE
    return _final(entry.entry_id, label, "downgraded", reason, **fields)


@dataclass
class _Fusion:
    extract: ExtractOutput
    bundle: EvidenceBundle
    classify: ClassifyStageOutput | None
    verify: VerifyStageOutput | None
    validations: list[RepairValidation] = field(default_factory=list)
    dropped: dict[str, list[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.rows = rows_by_entry(self.bundle.evidence)
        self.incomplete = frozenset(self.extract.incomplete_files)
        self.answers: dict[str, Verdict] = {}
        for answer in self.classify.verdicts if self.classify else ():
            self.answers.setdefault(answer.entry_id, answer)
        self.checks: dict[str, set[Label]] = {}
        for result in self.verify.results if self.verify else ():
            self.checks.setdefault(result.entry_id, set()).add(result.verifier_label)

    def _record(self, entry: Entry, failed_rules: Sequence[str] = ()) -> None:
        check = RepairValidation(
            entry_id=entry.entry_id, ok=not failed_rules, failed_rules=tuple(failed_rules)
        )
        self.validations.append(check)

    def _deterministic(self, entry: Entry, reason: str) -> FinalVerdict:
        """The repair code proves without a model, else the entry is downgraded."""
        rows = self.rows.get(entry.entry_id, [])
        repair = deterministic_repair(entry, rows, claim_tokens(entry, rows))
        if repair and entry.file in self.incomplete:
            self._record(entry, ("R2",))
        elif repair:
            self._record(entry)
            return _final(
                entry.entry_id,
                Label.STALE_FACT,
                "deterministic",
                "DETERMINISTIC_REPAIR",
                cited_evidence=tuple(swap.evidence_id for swap in repair.substitutions),
                repair=repair,
            )
        return _downgraded(entry, reason)

    def _unanswered(self, entry: Entry) -> FinalVerdict:
        classify = self.classify
        if classify and entry.entry_id in classify.unclassified:
            return self._deterministic(entry, classify.unclassified[entry.entry_id])
        if classify and classify.verdicts:
            return _downgraded(entry, "SCHEMA_INVALID")  # answered, but not about this entry
        degraded = classify.degraded_reason if classify else None
        if degraded is None and not needs_model(self.bundle):  # T6: the model was not called
            label = Label.VALID
            return _final(entry.entry_id, label, "deterministic", "NO_CHANGED_EVIDENCE")
        if classify and degraded is None:
            return _downgraded(entry, "SCHEMA_INVALID")
        return self._deterministic(entry, degraded or "MODEL_UNAVAILABLE")

    def _answered(self, entry: Entry, answer: Verdict) -> FinalVerdict:
        cited = answer.cited_evidence
        own = {row.evidence_id for row in self.rows.get(entry.entry_id, [])}
        if not own.issuperset(cited):  # invented, or another entry's row (MPI section 7)
            return _downgraded(entry, "CITED_EVIDENCE_MISSING", cited_evidence=cited)
        if reason := SETTLED_LABELS.get(answer.label):
            return _final(
                entry.entry_id, answer.label, "classifier_valid", reason, cited_evidence=cited
            )
        return self._flagged(entry, answer)

    def _flagged(self, entry: Entry, answer: Verdict) -> FinalVerdict:
        failed = self.verify is None or self.verify.failed
        checked = set() if failed else self.checks.get(entry.entry_id, set())
        if checked - {answer.label}:
            return _downgraded(entry, "VERIFIER_DISAGREED", cited_evidence=answer.cited_evidence)
        if entry.protected and answer.label in CHANGE_LABELS:
            self._record(entry, ("R2",))
            return _downgraded(
                entry,
                "PROTECTED_ENTRY",
                cited_evidence=answer.cited_evidence,
                needs_human_review=True,
            )
        if failed:
            return self._deterministic(entry, "VERIFIER_DISAGREED")
        if not checked:  # unverified: the verifier gave no result for this entry
            return self._deterministic(entry, "SCHEMA_INVALID")
        if answer.label == Label.STALE_FACT:
            return self._stale(entry, answer)
        return self._agreed(entry, answer, "AGREED")

    def _agreed(
        self, entry: Entry, answer: Verdict, reason: str, repair: Repair | None = None
    ) -> FinalVerdict:
        return _final(
            entry.entry_id,
            answer.label,
            "classifier+verifier",
            reason,
            cited_evidence=answer.cited_evidence,
            repair=repair,
            needs_human_review=repair is None,
        )

    def _stale(self, entry: Entry, answer: Verdict) -> FinalVerdict:
        if entry.normative:
            self._record(entry, ("R2",))
            return self._agreed(entry, answer, "NORMATIVE_ENTRY")
        rows = self.rows.get(entry.entry_id, [])
        tokens = claim_tokens(entry, rows)
        _, dropped = filter_stale_tokens(answer.stale_tokens, tokens)
        if dropped:
            self.dropped[entry.entry_id] = dropped
        repair = build_substitution_repair(entry, set(answer.stale_tokens), rows, tokens)
        if repair is None:
            return self._agreed(entry, answer, "NO_DETERMINISTIC_REPAIR")
        failed = validate_repair(entry, repair, rows, Label.STALE_FACT).failed_rules
        if entry.file in self.incomplete and "R2" not in failed:
            failed = ("R2", *failed)
        self._record(entry, failed)
        if failed:
            return self._agreed(entry, answer, "REPAIR_INVALID")
        return self._agreed(entry, answer, "AGREED", repair)

    def base_verdicts(self, verified: Sequence[VerifiedRepair]) -> list[FinalVerdict]:
        """Merge-base entries in file order. Entries beyond the cap get no verdict."""
        proven = {pair.base_entry_id: pair for pair in verified}
        evaluated = set(self.bundle.evaluated_entry_ids)
        found = []
        for entry in self.extract.base_entries:
            if entry.edited_in_pr and not entry.protected:  # judged by code alone (C2)
                found.append(_edited(entry, proven.get(entry.entry_id)))
            elif entry.entry_id in evaluated:
                answer = self.answers.get(entry.entry_id)
                if answer is None:
                    found.append(self._unanswered(entry))
                else:
                    found.append(self._answered(entry, answer))
        return found

    def head_verdicts(self, verified: Sequence[VerifiedRepair]) -> list[FinalVerdict]:
        """New head entries that name something head does not have (LLD section 2.1)."""
        known = {entry.entry_id for entry in self.extract.base_entries}
        known |= {pair.head_entry_id for pair in verified}
        found = []
        for entry in self.extract.head_entries:
            if entry.entry_id in known:
                continue
            if failing := head_fact_failures(entry, self.rows.get(entry.entry_id, [])):
                found.append(
                    _final(
                        entry.entry_id,
                        Label.STALE_FACT,
                        "deterministic",
                        "HEAD_FACT_MISSING",
                        cited_evidence=tuple(failing),
                        needs_human_review=True,
                    )
                )
        return found


def _edited(entry: Entry, pair: VerifiedRepair | None) -> FinalVerdict:
    if pair is None:
        label = Label.INSUFFICIENT_EVIDENCE
        return _final(entry.entry_id, label, "not_evaluated", "EDITED_IN_PR")
    cited = tuple(swap.evidence_id for swap in pair.substitutions)
    return _final(
        entry.entry_id, Label.VALID, "deterministic", "REPAIRED_IN_PR", cited_evidence=cited
    )


def decide(
    extract: ExtractOutput,
    bundle: EvidenceBundle,
    classify: ClassifyStageOutput | None,
    verify: VerifyStageOutput | None,
) -> Decision:
    fusion = _Fusion(extract, bundle, classify, verify)
    # An incomplete file is never repaired, so nothing in it is a proven repair (R2).
    complete = [e for e in extract.base_entries if e.file not in fusion.incomplete]
    verified = find_verified_repairs(complete, extract.head_entries, bundle.evidence)
    verdicts = [*fusion.base_verdicts(verified), *fusion.head_verdicts(verified)]
    return Decision(
        verdicts=tuple(verdicts),
        validations=tuple(fusion.validations),
        verified=verified,
        dropped_tokens=fusion.dropped,
    )


def fuse(
    extract: ExtractOutput,
    bundle: EvidenceBundle,
    classify: ClassifyStageOutput | None,
    verify: VerifyStageOutput | None,
) -> tuple[FinalVerdict, ...]:
    return decide(extract, bundle, classify, verify).verdicts
