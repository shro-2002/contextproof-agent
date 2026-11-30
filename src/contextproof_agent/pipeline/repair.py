"""Substitution repairs built by code from evidence (LLD sections 2.1, 3.2 and 6.1). Pure.

Models never write instruction text (ADR-021): a model value only selects claim tokens
the entry already has, and the new text comes from `replacement_value`.
"""

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence

from contextproof_agent.analysis.claims import (
    MAX_COMMAND_CHARS,
    MAX_TOKENS_PER_ENTRY,
    ClaimTokenWithSpans,
)
from contextproof_agent.analysis.evidence import (
    NOT_READ,
    deterministic_stale_tokens,
    replacement_value,
)
from contextproof_agent.domain.models import (
    Entry,
    Evidence,
    ExtractOutput,
    GuardFinding,
    Repair,
    Substitution,
    VerifiedRepair,
)
from contextproof_agent.policy.repair_validator import (
    REPLACEMENT_KINDS,
    apply_substitutions,
    claim_tokens,
    replaceable_token,
    validate_repair,
)

# At most this many causes are listed per finding, so a list this long may be cut and is
# never exempt (ruling 2026-11-29).
MAX_GUARD_CAUSES = 50
COMMAND_CHAIN = re.compile(r"[;&|]")
CHAINS_ANYWHERE = ("&&", "||")


def rows_by_entry(evidence: Iterable[Evidence]) -> dict[str, list[Evidence]]:
    """The evidence helpers read one entry's rows only (ruling 2026-11-29)."""
    grouped: defaultdict[str, list[Evidence]] = defaultdict(list)
    for row in evidence:
        grouped[row.entry_id].append(row)
    return dict(grouped)


def filter_stale_tokens(
    stale: Iterable[str], tokens: Sequence[ClaimTokenWithSpans]
) -> tuple[list[str], list[str]]:
    """The model's values split into claim tokens of the entry and everything else."""
    known = {token.value for token in tokens}
    values = list(dict.fromkeys(stale))
    return (
        [value for value in values if value in known],
        [value for value in values if value not in known],
    )


def _derived_scripts(value: str, tokens: Sequence[ClaimTokenWithSpans]) -> list[str]:
    """The script tokens written inside the command `value`."""
    commands = [s for t in tokens if t.kind == "command" and t.value == value for s in t.spans]
    return [
        token.value
        for token in tokens
        if token.kind == "script"
        and any(
            low <= start and end <= high for start, end in token.spans for low, high in commands
        )
    ]


def _substitution(
    value: str, rows: Sequence[Evidence], tokens: Sequence[ClaimTokenWithSpans]
) -> Substitution | None:
    token = replaceable_token(tokens, value)
    new = replacement_value(rows, value)
    if token is None or new is None:
        return None
    kind = REPLACEMENT_KINDS[token.kind]
    sources = (r for r in rows if r.subject == value and r.changed and r.kind == kind)
    if (row := next(sources, None)) is None:
        return None
    return Substitution(old=value, new=new, evidence_id=row.evidence_id)


def _first_position(value: str, tokens: Sequence[ClaimTokenWithSpans]) -> int:
    return min(start for token in tokens if token.value == value for start, _ in token.spans)


def _is_fully_checked(
    entry: Entry, rows: Sequence[Evidence], tokens: Sequence[ClaimTokenWithSpans]
) -> bool:
    """Whether code saw every claim, so that no stale one can hide behind the repaired one.

    It did not past the token cap, in a chained or cut command (one script per line is
    read) or where the read budget ran out.
    """
    if len(tokens) >= MAX_TOKENS_PER_ENTRY or any(op in entry.text for op in CHAINS_ANYWHERE):
        return False
    if any(NOT_READ in (row.base_value, row.head_value) for row in rows):
        return False
    return not any(
        len(token.value) >= MAX_COMMAND_CHARS or COMMAND_CHAIN.search(token.value)
        for token in tokens
        if token.kind == "command"
    )


def build_substitution_repair(
    entry: Entry,
    stale_tokens: set[str],
    evidence: Sequence[Evidence],
    tokens: Sequence[ClaimTokenWithSpans],
) -> Repair | None:
    """Every stale token replaced, or no repair at all: never a partial one (C4)."""
    if entry.protected or entry.normative or entry.edited_in_pr:
        return None
    rows = [row for row in evidence if row.entry_id == entry.entry_id]
    if not _is_fully_checked(entry, rows, tokens):
        return None
    named, _ = filter_stale_tokens(stale_tokens, tokens)
    stale = deterministic_stale_tokens(entry, rows)
    for value in named:
        stale.update(_derived_scripts(value, tokens) or [value])
    swaps = [_substitution(value, rows, tokens) for value in sorted(stale)]
    if not swaps or None in swaps:
        return None
    swaps.sort(key=lambda swap: _first_position(swap.old, tokens))
    repaired = apply_substitutions(entry.text, swaps, tokens)
    if repaired is None or repaired == entry.text:
        return None
    return Repair(
        entry_id=entry.entry_id,
        file=entry.file,
        line_start=entry.line_start,
        line_end=entry.line_end,
        original=entry.text,
        repaired=repaired,
        substitutions=tuple(swaps),
    )


def deterministic_repair(
    entry: Entry, evidence: Sequence[Evidence], tokens: Sequence[ClaimTokenWithSpans]
) -> Repair | None:
    """The repair code can prove alone: the model-outage path, verified repairs, the guard."""
    repair = build_substitution_repair(entry, set(), evidence, tokens)
    if repair is None or not validate_repair(entry, repair, evidence, None).ok:
        return None
    return repair


def find_verified_repairs(
    base_entries: Sequence[Entry], head_entries: Sequence[Entry], evidence: Sequence[Evidence]
) -> tuple[VerifiedRepair, ...]:
    """Edited unprotected entries whose new head text is byte for byte the code's repair."""
    base_ids = {entry.entry_id for entry in base_entries}
    unused: defaultdict[tuple, list[str]] = defaultdict(list)
    for head in head_entries:
        if head.entry_id not in base_ids:
            unused[(head.file, head.kind, head.heading_path, head.text)].append(head.entry_id)
    rows = rows_by_entry(evidence)
    verified = []
    for entry in base_entries:
        if not entry.edited_in_pr or entry.protected:
            continue
        # The repair this entry would have had if the PR had left it alone.
        untouched = entry.model_copy(update={"edited_in_pr": False})
        own = rows.get(entry.entry_id, [])
        repair = deterministic_repair(untouched, own, claim_tokens(untouched, own))
        if repair is None:
            continue
        matches = unused.get((entry.file, entry.kind, entry.heading_path, repair.repaired))
        if matches:
            verified.append(
                VerifiedRepair(
                    base_entry_id=entry.entry_id,
                    head_entry_id=matches.pop(0),
                    file=entry.file,
                    substitutions=repair.substitutions,
                )
            )
    return tuple(verified)


def exempt_guard_findings(
    findings: Sequence[GuardFinding], verified: Sequence[VerifiedRepair]
) -> tuple[tuple[GuardFinding, ...], tuple[GuardFinding, ...]]:
    """`(effective, exempted)`: only a context change wholly explained by proven repairs.

    `line:<n>` causes are never entry ids, so they always keep their finding.
    """
    # Only renames excuse a change. A version token reads `tool=number` (LLD section 5.1);
    # no path or script contains "=".
    renames = [v for v in verified if not any("=" in swap.old for swap in v.substitutions)]
    proven = {i for pair in renames for i in (pair.base_entry_id, pair.head_entry_id)}
    effective: list[GuardFinding] = []
    exempted: list[GuardFinding] = []
    for finding in findings:
        causes = finding.cause_entry_ids
        is_complete = 0 < len(causes) < MAX_GUARD_CAUSES
        is_proven = finding.change == "context" and is_complete and proven.issuperset(causes)
        (exempted if is_proven else effective).append(finding)
    return tuple(effective), tuple(exempted)


def exempt_in_place(
    extract: ExtractOutput, verified: Sequence[VerifiedRepair]
) -> tuple[tuple[GuardFinding, ...], tuple[GuardFinding, ...]]:
    """`exempt_guard_findings`, counting only repairs that stayed put relative to the rule.

    Lines swapped around a rule are a change to its context, however exact each one is.
    """
    base = {entry.entry_id: entry.line_start for entry in extract.base_entries}
    head = {entry.entry_id: entry.line_start for entry in extract.head_entries}
    effective: list[GuardFinding] = []
    exempted: list[GuardFinding] = []
    for finding in extract.guard_findings:
        moved = head.get(finding.entry_id, 0) - base.get(finding.entry_id, 0)
        in_place = [p for p in verified if head[p.head_entry_id] - base[p.base_entry_id] == moved]
        kept, dropped = exempt_guard_findings([finding], in_place)
        effective.extend(kept)
        exempted.extend(dropped)
    return tuple(effective), tuple(exempted)
