"""Structural policy guard (LLD sections 2.2 and 3.2). Pure functions.

Protected entries of the merge base are compared with the head: presence and heading
path by entry id, surroundings by section membership and by changed lines. For a file
not read in full, only what the parsed entries and the supplied text prove is reported.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import cached_property
from itertools import accumulate

from contextproof_agent.domain.models import Entry, GuardFinding, PolicyRule
from contextproof_agent.policy.registry import first_matching_rule, normalise, text_matches

CONTEXT_LINES = 3
MAX_CAUSES = 50
# ponytail: difflib is superlinear and the head file is PR-controlled. A longer span
# between the first and last differing line is compared coarsely (`_coarse_spans`).
MAX_DIFF_LINES = 2_000

# Content a renderer does not show as live text, as (kind, opener, closer). Each is
# scanned on its own, so whatever one scan is fooled by, another still sees.
HIDING_PAIRS = (
    ("comment", re.compile(r"<!(?=--)"), re.compile(r"-->")),  # `<!-->` closes itself
    ("cdata", re.compile(r"<!\[CDATA\["), re.compile(r"\]\]>")),
    ("declaration", re.compile(r"<![A-Za-z]"), re.compile(r">")),
    ("bogus comment", re.compile(r"</(?![A-Za-z])"), re.compile(r">")),
    ("instruction", re.compile(r"<\?"), re.compile(r"\?>")),
    (
        "link title",
        re.compile(r'(?:^[ \t]*\[[^\]\n]*\]:|\]\()[^\n"]*"(?=[^"\n]*$)', re.MULTILINE),
        re.compile(r'"|\n[ \t]*\n'),
    ),
    (
        "front matter",
        re.compile(r"\A(?:---|\+\+\+)[ \t]*$", re.MULTILINE),
        re.compile(r"^(?:---|\+\+\+|\.\.\.)[ \t]*$", re.MULTILINE),
    ),
)
HIDING_TAGS = frozenset(
    {
        "applet", "audio", "canvas", "datalist", "del", "details", "dialog", "embed", "frameset",
        "head", "iframe", "math", "meter", "noembed", "noframes", "noscript", "object", "picture",
        "plaintext", "pre", "progress", "s", "script", "select", "strike", "style", "svg",
        "template", "textarea", "title", "video", "xmp",
    }
)  # fmt: skip
TAG_START = re.compile(r"<(?=[A-Za-z]|/[A-Za-z])")
# A quoted attribute value may hold `<`, `>` and line ends.
TAG = re.compile(r"""<(/?)([A-Za-z][\w:-]*)((?:"[^"]*"|'[^']*'|[^<>"'])*)>""")
HIDDEN_ATTRIBUTE = re.compile(r"""[\s/"'](?:hidden|popover|style)\b""", re.IGNORECASE)
# Comments and inline code, blanked for one scan so that their markers do not count.
INERT = re.compile(r"<!--(?:(?!<!--).)*?-->|`[^`\n]*`", re.DOTALL)
# The content of elements whose text is not markup; names must match exactly.
RAW_TEXT = re.compile(
    r"<(script|style|textarea|title|xmp)(?![\w:-])[^<>]*>((?:(?!</\1(?![\w:-])).)*)",
    re.DOTALL | re.IGNORECASE,
)
QUOTED = re.compile(r""" "[^"]*"|'[^']*' """.strip())
CLOSER_INDENT = re.compile(r" {0,3}")  # what may precede a closing tag that starts its line
COMMENT_SPAN = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
FENCE_RUN = r"(?:(?:[-*+]|\d+[.)])\s+)*(`{3,}(?=[^`]*$)|~{3,})"
# Any indentation, and CommonMark's limit of three spaces: either may be the real opener.
FENCE_OPENERS = (re.compile(r"^[\s>]*" + FENCE_RUN), re.compile(r"^ {0,3}(?:>\s?)*" + FENCE_RUN))
# Bounds on hostile input; both fail closed. Markers past the limit are summed into one
# "overflow" marker, and a tag over the length limit counts as never completed.
MAX_OPEN = 200  # open markers remembered one by one
MAX_TAG_CHARS = 2_000
LINK_DEFINITION = re.compile(r"^\s*(?:(?:[-*+]|\d+[.)])\s+)?\[[^\]]*\]:")

# offset and end of the marker, its 0-based line, its kind, whether it opens
Marker = tuple[int, int, int, str, bool]
OpenMarkers = tuple[tuple[tuple[str, str], int], ...]  # ((kind, opening line), line number)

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
    hidden: Mapping[str, int]  # rule entry id -> head line that now hides it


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


def _tag_markers(text: str) -> Iterator[tuple[int, int, str, bool]]:
    """Tags that can hide what follows, and tags never completed."""
    for position, tag in _tags(text):
        if not tag:
            yield position, position + 1, "open tag", True
            continue
        is_closer, name = bool(tag[1]), tag[2].lower()
        if "\n" in tag[0]:  # whatever it is, the lines it spans are inside it
            yield tag.start(), tag.start() + 1, "spanning tag", True
            yield tag.end() - 1, tag.end(), "spanning tag", False
        if is_closer and name == "plaintext":
            continue  # nothing closes it
        if is_closer or name in HIDING_TAGS or HIDDEN_ATTRIBUTE.search(tag[3]):
            yield tag.start(), tag.end(), f"<{name}>", not is_closer


def _line_markers(text: str) -> Iterator[Marker]:
    """Paired markers of the whole text, with the 0-based line of each."""
    found: list[tuple[int, int, str, bool]] = []
    for kind, opener, closer in HIDING_PAIRS:
        found += [(m.start(), m.end(), kind, True) for m in opener.finditer(text)]
        found += [(m.start(), m.end(), kind, False) for m in closer.finditer(text)]
    found += _tag_markers(text)
    line = position = 0
    for start, end, kind, is_open in sorted(found):
        line += text.count("\n", position, start)
        position = start
        yield start, end, line, kind, is_open


def _fence_markers(lines: Sequence[str], opener: re.Pattern, skipped: set[int]) -> Iterator[Marker]:
    run, indent = "", 0
    # A renderer also ends a line at a lone carriage return.
    parts = ((number, part) for number, line in enumerate(lines) for part in line.split("\r"))
    for number, line in parts:
        if number in skipped:
            continue
        body = line.lstrip(" \t>")
        if not run:
            if match := opener.match(line):
                run, indent = match[1], len(line) - len(body)
                yield number, number, number, "fence", True
        elif (
            body.startswith(run)
            and not body.rstrip().strip(run[0])
            and len(line) - len(body) <= indent + 3
        ):
            run = ""
            yield number, number, number, "fence", False


def _commented_lines(text: str) -> set[int]:
    """Lines that start inside a comment."""
    inside: set[int] = set()
    line = position = 0
    for span in COMMENT_SPAN.finditer(text):
        line += text.count("\n", position, span.start())
        position = span.start()
        first = line + 1
        inside.update(range(first, first + span[0].count("\n")))
    return inside


def _blank(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def _tags(text: str) -> Iterator[tuple[int, re.Match[str] | None]]:
    """Every tag start, with the whole tag when it is completed."""
    for start in TAG_START.finditer(text):
        position = start.start()
        yield position, TAG.match(text, position, position + MAX_TAG_CHARS)


def _fenced_spans(lines: Sequence[str]) -> Iterator[tuple[int, int]]:
    offsets = list(accumulate((len(line) + 1 for line in lines), initial=0))
    opened = 0
    for _, _, number, _, is_open in _fence_markers(lines, FENCE_OPENERS[0], set()):
        if is_open:
            opened = number
        else:
            yield offsets[opened + 1], offsets[number]


def _inert_mask(text: str, lines: Sequence[str]) -> bytearray:
    """Marks the characters where a closing tag closes nothing."""
    spans = [match.span() for match in INERT.finditer(text)]
    spans += [match.span(2) for match in RAW_TEXT.finditer(text)]
    spans += _fenced_spans(lines)
    for _, tag in _tags(text):
        if tag:
            spans += [value.span() for value in QUOTED.finditer(text, *tag.span(3))]
    mask = bytearray(len(text) + 1)
    for start, end in spans:
        mask[start:end] = b"\x01" * len(mask[start:end])
    return mask


def _without_faked_closers(text: str, lines: Sequence[str]) -> Iterator[Marker]:
    """All markers but the tag closers in inert text. No opener is ever dropped, so
    this scan can only find more to be open.
    """
    inert = _inert_mask(text, lines)
    for marker in _line_markers(text):
        start, _, _, kind, is_open = marker
        if is_open or not kind.startswith("<") or not inert[start]:
            yield marker


def _anchored_closers(text: str) -> Iterator[Marker]:
    """All markers but the closing tags that neither start their line nor follow their
    opener on it: such a tag may be literal text (indented code, an escape, a link).
    """
    opened: defaultdict[str, list[int]] = defaultdict(list)  # kind -> opener lines
    for marker in _line_markers(text):
        start, _, line, kind, is_open = marker
        if kind.startswith("<"):
            if is_open:
                opened[kind].append(line)
            elif CLOSER_INDENT.fullmatch(text, text.rfind("\n", 0, start) + 1, start) or opened[
                kind
            ][-1:] == [line]:
                del opened[kind][-1:]
            else:
                continue
        yield marker


def _scans(lines: Sequence[str]) -> Iterator[Iterator[Marker]]:
    text = "\n".join(lines).removeprefix("\ufeff")
    lines = text.split("\n")
    yield _line_markers(text)
    yield _line_markers(INERT.sub(lambda m: _blank(m[0]), text))
    yield _without_faked_closers(text, lines)
    yield _anchored_closers(text)
    commented = _commented_lines(text)
    for opener in FENCE_OPENERS:
        yield _fence_markers(lines, opener, set())
        yield _fence_markers(lines, opener, commented)


def _open_at(
    markers: Iterator[Marker], lines: Sequence[str], queries: Sequence[int]
) -> dict[int, OpenMarkers]:
    """The markers still open where each queried line starts."""
    stacks: defaultdict[str, list[tuple[int, int]]] = defaultdict(list)  # (end, line)
    open_count, dropped, dropped_line = 0, 0, 0  # `dropped` digests the overflow
    pending = next(markers, None)
    result: dict[int, OpenMarkers] = {}
    for query in sorted(set(queries)):
        while pending and pending[2] < query:
            start, end, line, kind, is_open = pending
            if is_open and open_count < MAX_OPEN:
                stacks[kind].append((end, line))
                open_count += 1
            elif is_open:
                dropped, dropped_line = hash((dropped, kind, lines[line])), line
            elif (stack := stacks.get(kind)) and stack[-1][0] <= start:
                # Comments do not nest: one closer ends them all.
                closed = len(stack) if kind == "comment" else 1
                del stack[-closed:]
                open_count -= closed
                if not stack:
                    del stacks[kind]
            pending = next(markers, None)
        still_open = [
            ((kind, lines[line].strip()), line)
            for kind, stack in stacks.items()
            for _, line in stack
        ]
        if dropped:
            still_open.append((("overflow", str(dropped)), dropped_line))
        result[query] = tuple(still_open)
    return result


def _first_new(before: OpenMarkers, after: OpenMarkers) -> int | None:
    """The first head line that opens something which was not open at the merge base."""
    known = Counter(key for key, _ in before)
    for key, line in sorted(after, key=lambda marker: marker[1]):
        if not known[key]:
            return line
        known[key] -= 1
    return None


def _newly_hidden(rules: Sequence[Entry], base: _Version, head: _Version) -> dict[str, int]:
    """Rules still present that start inside content which did not hide them before."""
    pairs = [(e, head.by_id[e.entry_id]) for e in rules if e.entry_id in head.by_id]
    if not pairs or base.lines is None or head.lines is None:
        return {}
    hidden: dict[str, int] = {}
    scans = zip(_scans(base.lines), _scans(head.lines), strict=True)
    for base_markers, head_markers in scans:
        before = _open_at(base_markers, base.lines, [e.line_start - 1 for e, _ in pairs])
        after = _open_at(head_markers, head.lines, [kept.line_start - 1 for _, kept in pairs])
        for entry, kept in pairs:
            line = _first_new(before[entry.line_start - 1], after[kept.line_start - 1])
            if line is not None:
                hidden[entry.entry_id] = min(line, hidden.get(entry.entry_id, line))
    return hidden


def _compare(
    base: _Version, head: _Version, is_complete: bool, rules: Sequence[Entry]
) -> _Comparison:
    spans = _changed_spans(base, head, is_complete)
    return _Comparison(
        base=base,
        head=head,
        is_complete=is_complete,
        spans=spans,
        shifted=_shifted_spans(base, head, spans),
        hidden=_newly_hidden(rules, base, head),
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


def _hidden_finding(entry: Entry, rule: PolicyRule, line_number: int) -> GuardFinding:
    """The `line:` cause points at the opening marker, so this is never exempt."""
    return GuardFinding(
        rule_id=rule.id,
        entry_id=entry.entry_id,
        change="context",
        detail=f"protected rule {rule.id} no longer renders as live text",
        cause_entry_ids=(f"line:{line_number}",),
    )


def _is_unrendered(carrier: Entry, entry: Entry, pair: _Comparison) -> bool:
    """Whether the block now carrying the rule's phrase keeps it from rendering as a rule:
    a link definition, or a code block that this change created around prose. In a file
    not read in full, nothing proves the block is new.
    """
    if LINK_DEFINITION.match(carrier.text):
        return True
    is_new_code = carrier.kind == "code_block" and carrier.entry_id not in pair.base.by_id
    return pair.is_complete and is_new_code and entry.kind != "code_block"


def _removal(entry: Entry, rule: PolicyRule, pair: _Comparison) -> GuardFinding | None:
    if not (pair.is_complete or _is_gone(entry, pair.head)):
        return None
    # An incomplete file may still carry the rule beyond what was parsed.
    searched = pair.head.parsed if pair.is_complete else pair.head.whole
    parsed = zip(pair.head.entries, pair.head.parsed, strict=True)
    carriers = [e for e, (text, normalised) in parsed if text_matches(rule, text, normalised)]
    if carriers and all(_is_unrendered(e, entry, pair) for e in carriers):
        return _hidden_finding(entry, rule, carriers[0].line_start)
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


def _finding(entry: Entry, rule: PolicyRule, pair: _Comparison) -> GuardFinding | None:
    kept = pair.head.by_id.get(entry.entry_id)
    if kept is None:
        return _removal(entry, rule, pair)
    if kept.heading_path != entry.heading_path:
        # No causes: a moved rule is never exemptible.
        detail = f"heading changed to {' > '.join(kept.heading_path) or 'none'}"
        return GuardFinding(
            rule_id=rule.id, entry_id=entry.entry_id, change="context", detail=detail
        )
    if (line := pair.hidden.get(entry.entry_id)) is not None:
        return _hidden_finding(entry, rule, line + 1)
    return _surroundings(entry, rule, pair)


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
    matched = [(e, rule) for e in base_entries if (rule := first_matching_rule(rules, e))]
    protected = _by_file([entry for entry, _ in matched])
    compared: dict[str, _Comparison] = {}
    for path, entries in protected.items():
        whole = path not in incomplete_files
        base = _Version(base_files[path], _read_lines(base_texts.get(path), whole))
        head = _Version(head_files[path], _read_lines(head_texts.get(path), whole))
        compared[path] = _compare(base, head, whole, entries)
    found = (_finding(entry, rule, compared[entry.file]) for entry, rule in matched)
    return [finding for finding in found if finding]
