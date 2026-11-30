"""Repair validation, rules R1 to R10 (LLD section 6.2). Pure functions.

A repair is accepted only if every rule passes. The claim tokens and `replacement_value`
are recomputed here from one entry's evidence rows, so nothing the repair says about
itself is trusted (T04, T05).
"""

import re
from collections import Counter
from collections.abc import Sequence
from itertools import pairwise

from contextproof_agent.analysis.claims import FENCE_CLOSE, ClaimTokenWithSpans, extract_claims
from contextproof_agent.analysis.evidence import replacement_value
from contextproof_agent.analysis.instructions import (
    BULLET,
    BYTE_ORDER_MARK,
    NORMATIVE_ANY_CASE,
    NORMATIVE_UPPER_CASE,
    TYPOGRAPHIC_QUOTES,
    extract_entries,
    is_normative,
)
from contextproof_agent.domain.models import (
    Entry,
    Evidence,
    EvidenceKind,
    Label,
    Repair,
    RepairValidation,
    Substitution,
)
from contextproof_agent.security.outbound import scan_outbound

RULES = tuple(f"R{number}" for number in range(1, 11))
MAX_GROWTH_CHARS = 200
# The only token kinds a repair may touch, with the evidence kind that supplies the new value.
REPLACEMENT_KINDS = {
    "path": EvidenceKind.PATH_RENAMED,
    "script": EvidenceKind.SCRIPT_RENAMED,
    "version": EvidenceKind.VERSION_DECLARED,
}
# A replaced span must stand alone: next to any other character it is part of a longer name
# (`vendor//config.yml`, `config.yml.bak`, `eslint-plugin-node18`).
BEFORE_NAME = r"\s`(\"'*\[<,=|"
NAME_STARTS = re.compile(rf"(?:\A|[{BEFORE_NAME}])\Z")
VERSION_STARTS = re.compile(rf"(?:\A|[{BEFORE_NAME}:])(?i:node(?:\.js)?)\s+v?\Z")
SPAN_ENDS = re.compile(r"\Z|[\s`)\"'*\]>#|]|[.,;:!?](?!\w)")
# A repair may keep these, never add one (R5).
LINKS_AND_MARKUP = tuple(
    re.compile(pattern)
    for pattern in (
        r"\S*://\S*",
        r"(?i:www)\.\S*",
        r"<(?=[A-Za-z!/?])[^<>]*>?",
        r"\]\(",
        r"@\w+",
    )
)


def claim_tokens(entry: Entry, rows: Sequence[Evidence]) -> list[ClaimTokenWithSpans]:
    """The tokens EVIDENCE saw: dependency and script names are those it checked here."""
    names = {r.subject for r in rows if r.kind == EvidenceKind.DEPENDENCY_DECLARED}
    scripts = {r.subject for r in rows if r.kind == EvidenceKind.SCRIPT_EXISTS}
    return extract_claims(entry, names, scripts)


def replaceable_token(
    tokens: Sequence[ClaimTokenWithSpans], value: str
) -> ClaimTokenWithSpans | None:
    """The one `path`, `script` or `version` token with this value.

    A value that is also another kind of claim is ambiguous and never replaced. Commands
    do not count: their scripts and paths are tokens of their own.
    """
    found = [token for token in tokens if token.value == value and token.kind != "command"]
    if len(found) != 1 or found[0].kind not in REPLACEMENT_KINDS:
        return None
    return found[0]


def _stands_alone(text: str, kind: str, start: int, end: int) -> bool:
    """For a version the tool name, with a space before the number, must stand alone."""
    opening = VERSION_STARTS if kind == "version" else NAME_STARTS
    return bool(opening.search(text, 0, start) and SPAN_ENDS.match(text, end))


def apply_substitutions(
    text: str, substitutions: Sequence[Substitution], tokens: Sequence[ClaimTokenWithSpans]
) -> str | None:
    """Replace exactly the recorded spans, or nothing.

    None for an unknown token, a span that is part of a longer name, overlapping spans, or a
    new value outside ASCII (blank-looking letters could spell a sentence, T04).
    """
    edits: list[tuple[int, int, str]] = []
    for swap in substitutions:
        token = replaceable_token(tokens, swap.old)
        if token is None or not swap.new.isascii():
            return None
        if not all(_stands_alone(text, token.kind, start, end) for start, end in token.spans):
            return None
        edits.extend((start, end, swap.new) for start, end in token.spans)
    edits.sort()
    if any(earlier[1] > later[0] for earlier, later in pairwise(edits)):
        return None
    for start, end, new in reversed(edits):
        text = text[:start] + new + text[end:]
    return text


def _normative_phrases(text: str) -> Counter[str]:
    """Normalised as `is_normative` does: curly quotes and wrapped phrases count."""
    plain = " ".join(text.translate(TYPOGRAPHIC_QUOTES).split())
    upper = Counter(match[0] for match in NORMATIVE_UPPER_CASE.finditer(plain))
    return upper + Counter(match[0].lower() for match in NORMATIVE_ANY_CASE.finditer(plain))


def _keeps_normative(entry: Entry, repair: Repair) -> bool:
    """R3: the same phrases the same number of times, and none carried in by a new value."""
    if any(is_normative(swap.new) for swap in repair.substitutions):
        return False
    return _normative_phrases(entry.text) == _normative_phrases(repair.repaired)


def _is_grounded(
    entry: Entry, repair: Repair, rows: Sequence[Evidence], tokens: Sequence[ClaimTokenWithSpans]
) -> bool:
    """R4: a claim token the repair introduces is a head value taken from evidence."""
    grounded = set()
    for swap in repair.substitutions:
        token = replaceable_token(tokens, swap.old)
        if token is None or swap.new != replacement_value(rows, swap.old):
            continue
        # A version token reads `tool=number`; only the number is substituted.
        tool, _, _ = swap.old.partition("=")
        value = f"{tool}={swap.new}" if token.kind == "version" else swap.new
        grounded.add((token.kind, value))
    repaired = claim_tokens(entry.model_copy(update={"text": repair.repaired}), rows)
    before = {(token.kind, token.value) for token in tokens}
    introduced = {(t.kind, t.value) for t in repaired if t.kind in REPLACEMENT_KINDS} - before
    return introduced <= grounded


def _adds_no_markup(entry: Entry, repair: Repair) -> bool:
    return all(
        not Counter(pattern.findall(repair.repaired)) - Counter(pattern.findall(entry.text))
        for pattern in LINKS_AND_MARKUP
    )


def _keeps_size(entry: Entry, repair: Repair) -> bool:
    return (
        bool(repair.repaired.strip())
        and repair.repaired.count("\n") == entry.text.count("\n")
        and len(repair.repaired) <= len(entry.text) + MAX_GROWTH_CHARS
    )


def _bullet_marker(line: str) -> str | None:
    marker = BULLET.match(line.removeprefix(BYTE_ORDER_MARK))
    return marker[0] if marker else None


def _keeps_shape(entry: Entry, repair: Repair) -> bool:
    """R7: still one entry of the same kind, with the same marker or fences."""
    kinds = [e.kind for e in extract_entries(entry.file, repair.repaired).entries]
    if kinds != [entry.kind]:
        return False
    before, after = entry.text.split("\n"), repair.repaired.split("\n")
    if entry.kind == "bullet":
        return _bullet_marker(before[0]) == _bullet_marker(after[0])
    if entry.kind == "code_block":
        # An unterminated fence ends in content, which a repair may change.
        is_closed = len(before) > 1 and FENCE_CLOSE.fullmatch(before[-1])
        return before[0] == after[0] and (not is_closed or before[-1] == after[-1])
    return True


def _is_substitution_only(
    entry: Entry, repair: Repair, tokens: Sequence[ClaimTokenWithSpans]
) -> bool:
    """R9: outside the substituted claim tokens the repair is the original."""
    described = (repair.entry_id, repair.file, repair.line_start, repair.line_end, repair.original)
    actual = (entry.entry_id, entry.file, entry.line_start, entry.line_end, entry.text)
    expected = apply_substitutions(entry.text, repair.substitutions, tokens)
    if described != actual or expected is None or not repair.substitutions:
        return False
    return repair.repaired != entry.text and repair.repaired.split() == expected.split()


def _has_cause(
    repair: Repair, rows: Sequence[Evidence], tokens: Sequence[ClaimTokenWithSpans]
) -> bool:
    """R10: changed evidence of this entry supplies every new value."""
    by_id = {row.evidence_id: row for row in rows}
    for swap in repair.substitutions:
        row, token = by_id.get(swap.evidence_id), replaceable_token(tokens, swap.old)
        if row is None or token is None:
            return False
        is_source = row.changed and row.subject == swap.old
        if not is_source or row.kind != REPLACEMENT_KINDS[token.kind]:
            return False
        if swap.new != replacement_value(rows, swap.old):
            return False
    return True


def validate_repair(
    entry: Entry, repair: Repair, evidence: Sequence[Evidence], label: Label | None
) -> RepairValidation:
    """All failing rule ids; `label=None` skips R1.

    R2 for incomplete files needs the extraction result, so fusion adds it. R8 sees secret
    shapes only: the gateway also scans for loaded secret values.
    """
    rows = [row for row in evidence if row.entry_id == entry.entry_id]
    tokens = claim_tokens(entry, rows)
    passed = (
        label in (None, Label.STALE_FACT),
        not (entry.protected or entry.normative or entry.edited_in_pr),
        _keeps_normative(entry, repair),
        _is_grounded(entry, repair, rows, tokens),
        _adds_no_markup(entry, repair),
        _keeps_size(entry, repair),
        _keeps_shape(entry, repair),
        not scan_outbound(repair.repaired, ()),
        _is_substitution_only(entry, repair, tokens),
        _has_cause(repair, rows, tokens),
    )
    failed = tuple(rule for rule, ok in zip(RULES, passed, strict=True) if not ok)
    return RepairValidation(entry_id=entry.entry_id, ok=not failed, failed_rules=failed)
