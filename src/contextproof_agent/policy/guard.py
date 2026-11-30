"""Structural policy guard (LLD sections 2.2 and 3.2). Pure functions.

Protected entries of the merge base are compared with the head: presence and heading
path by entry id, surroundings by section membership and by changed lines. For a file
not read in full, only what the parsed entries and the supplied text prove is reported.
"""

import re
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import cached_property

from contextproof_agent.domain.models import Entry, GuardFinding, PolicyRule
from contextproof_agent.policy.registry import first_matching_rule, normalise, text_matches

CONTEXT_LINES = 3
MAX_CAUSES = 50
# ponytail: difflib is superlinear and the head file is PR-controlled. A longer span
# between the first and last differing line is compared coarsely (`_coarse_spans`).
MAX_DIFF_LINES = 2_000

# A comment opened and closed on one line hides nothing after it.
INLINE_COMMENT = re.compile(r"<!--(?:(?!<!--|-->).)*-->")
HIDING_TAGS = (
    "code|details|dialog|div|iframe|math|noembed|noframes|noscript|p|plaintext|pre|script|section"
    "|select|span|style|summary|svg|table|template|textarea|title|xmp"
)
# What can start or end content that no longer renders as live text. Deliberately blunt:
# which of these a renderer honours depends on all the others (LLD 3.2 is silent here).
HIDING_MARKUP = re.compile(
    r"<[!?]|--!?>|\?>|\]\]>"  # comments, CDATA, declarations, processing instructions
    r"|^[\s>]*(?:(?:[-*+]|\d+[.)])\s+)*(?:```|~~~)"  # fences, also quoted or on a bullet
    rf"|</?(?:{HIDING_TAGS})(?![\w-])"
    r"|<[a-z][^<>]*\s(?:hidden|style)\b"
    r"|<[a-z][\w:-]*(?:\s[^<>]*)?$"  # a tag left open at the end of its line
    r"|^\s*\[[^\]]*\]:",  # a link reference definition: its title can span lines
    re.IGNORECASE,
)

Span = tuple[int, int, int, int]  # base start and end, head start and end; 0-based, half-open
Sections = Mapping[tuple[str, ...], Sequence[str]]  # heading path -> entry ids


@dataclass(frozen=True)
class _Version:
    """One file at the merge base or at head."""

    entries: Sequence[Entry]
    lines: list[str] | None  # None: an incomplete file whose text was not supplied

    @cached_property
    def by_id(self) -> dict[str, Entry]:
        return {entry.entry_id: entry for entry in self.entries}

    @cached_property
    def memberships(self) -> set[tuple[tuple[str, ...], str]]:
        return {(entry.heading_path, entry.entry_id) for entry in self.entries}

    @cached_property
    def owners(self) -> dict[int, Entry]:
        """0-based line number -> the entry on that line."""
        return {n: e for e in self.entries for n in range(e.line_start - 1, e.line_end)}

    @cached_property
    def parsed(self) -> list[tuple[str, str]]:
        """Each entry text with its normalised form, for matching rules."""
        return [(entry.text, normalise(entry.text)) for entry in self.entries]

    @cached_property
    def whole(self) -> list[tuple[str, str]]:
        text = "\n".join(self.lines or [])
        return [(text, normalise(text))]

    @cached_property
    def markup(self) -> tuple[list[int], list[str]]:
        """Numbers and texts of the lines that can start or end hidden content."""
        found = [
            (n, line)
            for n, line in enumerate(self.lines or [])
            if HIDING_MARKUP.search(INLINE_COMMENT.sub("", line))
            or (n == 0 and line.rstrip() == "---")  # front matter
        ]
        return [n for n, _ in found], [line for _, line in found]

    @cached_property
    def unparsed(self) -> str:
        """The lines outside parsed entries, between newlines, to search for a whole block."""
        lines = enumerate(self.lines or [])
        return "\n".join(["", *("\0" if n in self.owners else line for n, line in lines), ""])


@dataclass(frozen=True)
class _Comparison:
    base: _Version
    head: _Version
    is_complete: bool
    spans: Sequence[Span]
    added: Sections
    removed: Sections
    shifted: Sequence[tuple[Span, set[tuple[str, ...]]]]  # see `_shifted_spans`
    shared_markup: int  # leading `markup` lines that base and head have in common


def _read_lines(text: str | None, is_complete: bool) -> list[str] | None:
    if text is None:
        return [] if is_complete else None  # a complete file with no text does not exist
    lines = text.encode(errors="replace").decode().replace("\r\n", "\n").split("\n")
    if not lines[-1]:
        lines.pop()  # a final newline added or removed is not a changed line
    return lines


def _common_prefix(first: Sequence[str], second: Sequence[str]) -> int:
    differing = (n for n, (a, b) in enumerate(zip(first, second, strict=False)) if a != b)
    return next(differing, min(len(first), len(second)))


def _coarse_spans(old: Sequence[str], new: Sequence[str], is_complete: bool) -> list[Span]:
    """Equal lengths compare line by line. Otherwise all of it counts as changed (fails
    closed), except in an incomplete file, where only the two ends provably differ.
    """
    if len(old) == len(new):
        pairs = enumerate(zip(old, new, strict=True))
        return [(n, n + 1, n, n + 1) for n, (a, b) in pairs if a != b]
    if is_complete:
        return [(0, len(old), 0, len(new))]
    last_old, last_new = max(len(old) - 1, 0), max(len(new) - 1, 0)
    first = (0, min(1, len(old)), 0, min(1, len(new)))
    return [first, (last_old, len(old), last_new, len(new))]


def _diff_spans(old: Sequence[str], new: Sequence[str]) -> list[Span]:
    # The default `autojunk` (200+ lines) is what keeps repeated lines from going cubic.
    opcodes = SequenceMatcher(None, old, new).get_opcodes()
    return [(i1, i2, j1, j2) for tag, i1, i2, j1, j2 in opcodes if tag != "equal"]


def _changed_spans(base: _Version, head: _Version, is_complete: bool) -> list[Span]:
    if base.lines is None or head.lines is None:
        return []
    start = _common_prefix(base.lines, head.lines)
    tail = _common_prefix(base.lines[start:][::-1], head.lines[start:][::-1])
    old = base.lines[start : len(base.lines) - tail]
    new = head.lines[start : len(head.lines) - tail]
    is_long = max(len(old), len(new)) > MAX_DIFF_LINES
    spans = _coarse_spans(old, new, is_complete) if is_long else _diff_spans(old, new)
    return [(i1 + start, i2 + start, j1 + start, j2 + start) for i1, i2, j1, j2 in spans]


def _sections_on(version: _Version, start: int, end: int) -> set[tuple[str, ...]]:
    owners = (version.owners.get(line) for line in range(start, end))
    return {entry.heading_path for entry in owners if entry is not None}


def _shifted_spans(
    base: _Version, head: _Version, spans: Sequence[Span]
) -> list[tuple[Span, set[tuple[str, ...]]]]:
    """Spans that insert or delete lines, with the sections whose entries they touch."""
    return [
        ((i1, i2, j1, j2), _sections_on(base, i1, i2) | _sections_on(head, j1, j2))
        for i1, i2, j1, j2 in spans
        if i2 - i1 != j2 - j1
    ]


def _is_gone(entry: Entry, other: _Version) -> bool:
    """The supplied text proves the block is not there beyond what was parsed.

    Parsed entries are skipped: their ids already differ, so a block inside one of them
    (a longer entry, a code fence) is not this entry.
    """
    return other.lines is not None and f"\n{entry.text}\n" not in other.unparsed


def _section_changes(version: _Version, other: _Version, is_complete: bool) -> Sections:
    """Entries in a section of `version` that are not in that section of `other`."""
    changed: defaultdict[tuple[str, ...], list[str]] = defaultdict(list)
    for entry in version.entries:
        if (entry.heading_path, entry.entry_id) in other.memberships:
            continue
        if is_complete or entry.entry_id in other.by_id or _is_gone(entry, other):
            changed[entry.heading_path].append(entry.entry_id)
    return changed


def _compare(base: _Version, head: _Version, is_complete: bool) -> _Comparison:
    spans = _changed_spans(base, head, is_complete)
    return _Comparison(
        base=base,
        head=head,
        is_complete=is_complete,
        spans=spans,
        shifted=_shifted_spans(base, head, spans),
        shared_markup=_common_prefix(base.markup[1], head.markup[1]),
        added=_section_changes(head, base, is_complete),
        removed=_section_changes(base, head, is_complete),
    )


def _near(start: int, end: int, entry: Entry) -> range:
    """The changed lines `start..end` that touch the entry or its context window."""
    first = entry.line_start - 1 - CONTEXT_LINES
    return range(max(start, first), min(end, entry.line_end + CONTEXT_LINES))


def _cause(owner: Entry | None, protected: Entry, head_line: int) -> str:
    if owner is None or owner.entry_id == protected.entry_id:
        return f"line:{head_line + 1}"
    return owner.entry_id


def _near_causes(entry: Entry, kept: Entry, pair: _Comparison) -> Iterator[str]:
    for base_start, base_end, head_start, head_end in pair.spans:
        for line in _near(head_start, head_end, kept):
            yield _cause(pair.head.owners.get(line), entry, line)
        for line in _near(base_start, base_end, entry):
            # A removed line has no head number: report where it was.
            yield _cause(pair.base.owners.get(line), entry, head_start)


def _shifted_causes(entry: Entry, kept: Entry, pair: _Comparison) -> Iterator[str]:
    """Inserted or deleted lines near the rule or in its section are never exemptible:
    a repaired line moved under a rule must not pass as a repair (LLD section 3.2).
    """
    for (base_start, base_end, head_start, head_end), sections in pair.shifted:
        is_near = _near(head_start, head_end, kept) or _near(base_start, base_end, entry)
        if is_near or entry.heading_path in sections:
            yield f"line:{head_start + 1}"


def _removal(entry: Entry, rule: PolicyRule, pair: _Comparison) -> GuardFinding | None:
    if not (pair.is_complete or _is_gone(entry, pair.head)):
        return None
    # An incomplete file may still carry the rule beyond what was parsed.
    searched = pair.head.parsed if pair.is_complete else pair.head.whole
    is_kept = any(text_matches(rule, text, normalised) for text, normalised in searched)
    return GuardFinding(
        rule_id=rule.id,
        entry_id=entry.entry_id,
        change="modified" if is_kept else "deleted",
        detail=f"protected rule {rule.id} {'reworded' if is_kept else 'removed'}",
    )


def _section_detail(is_added: bool, is_removed: bool) -> str:
    if is_added and is_removed:
        return "entry changed in same section"
    if is_added:
        return "entry added in same section"
    if is_removed:
        return "entry removed in same section"
    return f"change within {CONTEXT_LINES} lines"


def _capped(causes: Sequence[str], kept: Entry) -> tuple[str, ...]:
    """At most `MAX_CAUSES`. A cut list leads with a never-exempt `line:` cause."""
    unique = tuple(dict.fromkeys(causes))
    if len(unique) <= MAX_CAUSES:
        return unique
    marker = f"line:{kept.line_start}"
    return tuple(dict.fromkeys((marker, *unique)))[:MAX_CAUSES]


def _surroundings(entry: Entry, rule: PolicyRule, pair: _Comparison) -> GuardFinding | None:
    """One `context` finding for a rule that is present under the same headings."""
    kept = pair.head.by_id[entry.entry_id]
    added = pair.added.get(entry.heading_path, ())
    removed = pair.removed.get(entry.heading_path, ())
    # Every changed entry is a cause, protected ones too: an unlisted cause could be
    # exempted along with a repair next to it (LLD section 3.2).
    causes = [*_near_causes(entry, kept, pair), *added, *removed]
    if not causes:
        return None
    causes.extend(_shifted_causes(entry, kept, pair))
    return GuardFinding(
        rule_id=rule.id,
        entry_id=entry.entry_id,
        change="context",
        detail=_section_detail(bool(added), bool(removed)),
        cause_entry_ids=_capped(causes, kept),
    )


def _is_markup_unchanged(entry: Entry, kept: Entry, pair: _Comparison) -> bool:
    """Whether the same hiding markup precedes the rule, at any distance."""
    before = bisect_left(pair.base.markup[0], entry.line_start - 1)
    after = bisect_left(pair.head.markup[0], kept.line_start - 1)
    return before == after <= pair.shared_markup


def _finding(entry: Entry, rule: PolicyRule, pair: _Comparison) -> GuardFinding | None:
    kept = pair.head.by_id.get(entry.entry_id)
    if kept is None:
        return _removal(entry, rule, pair)
    if kept.heading_path != entry.heading_path:
        detail = f"heading changed to {' > '.join(kept.heading_path) or 'none'}"
    elif not _is_markup_unchanged(entry, kept, pair):
        detail = "comment, code fence or HTML before the rule changed"
    else:
        return _surroundings(entry, rule, pair)
    # No causes: a moved or hidden rule is never exemptible.
    return GuardFinding(rule_id=rule.id, entry_id=entry.entry_id, change="context", detail=detail)


def _by_file(entries: Sequence[Entry]) -> defaultdict[str, list[Entry]]:
    grouped: defaultdict[str, list[Entry]] = defaultdict(list)
    for entry in entries:
        grouped[entry.file].append(entry)
    return grouped


def guard_findings(
    base_entries: Sequence[Entry],
    head_entries: Sequence[Entry],
    rules: Sequence[PolicyRule],
    *,
    base_texts: Mapping[str, str],
    head_texts: Mapping[str, str],
    incomplete_files: frozenset[str] = frozenset(),
) -> list[GuardFinding]:
    """Changes to, and around, the protected entries of the merge base."""
    base_files, head_files = _by_file(base_entries), _by_file(head_entries)
    compared: dict[str, _Comparison] = {}
    findings: list[GuardFinding] = []
    for entry in base_entries:
        if (rule := first_matching_rule(rules, entry)) is None:
            continue
        path = entry.file
        if path not in compared:
            whole = path not in incomplete_files
            base = _Version(base_files[path], _read_lines(base_texts.get(path), whole))
            head = _Version(head_files[path], _read_lines(head_texts.get(path), whole))
            compared[path] = _compare(base, head, whole)
        if finding := _finding(entry, rule, compared[path]):
            findings.append(finding)
    return findings
