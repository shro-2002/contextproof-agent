"""Secret redaction (LOW_LEVEL_DESIGN section 9; THREAT_MODEL T08).

ponytail: known token shapes plus exact loaded values only; no entropy detection and no
decoding of encoded secrets.
"""

import re
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from typing import NamedTuple

# Shorter loaded values would match ordinary text.
MIN_SECRET_CHARS = 8
LOADED_SECRET_KIND = "secret"
PATTERNS = (
    ("github_token", re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}")),
    ("github_pat", re.compile(r"github_pat_[A-Za-z0-9_]{60,}")),
    ("anthropic_key", re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}")),
    ("aws_access_key_id", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("slack_token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
)

# Private keys are matched as whole blocks, never just their armour lines.
PRIVATE_KEY_KIND = "private_key"
KEY_LABEL = r"[A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?"
BEGIN_KEY = re.compile(rf"-----BEGIN ({KEY_LABEL})-----")
END_KEY = re.compile(rf"-----END {KEY_LABEL}-----")
PUTTY_BEGIN = re.compile(r"PuTTY-User-Key-File-\d+:")
PUTTY_END = re.compile(r"Private-MAC:[ \t]*[0-9A-Fa-f]*")
# Walk-back for an END marker whose BEGIN was cut off (LLD section 9). Lines also end at the
# two-character escapes found inside JSON or YAML strings, also when escaped again. The backslash
# count is bounded: an unbounded run takes quadratic time on untrusted input.
LINE_BREAK = re.compile(r"\r\n?|\n|(?:\\{1,4}r)?\\{1,4}n")
WALK_BACK_LIMIT = 400
DIFF_MARKERS = ("+", "-", " ")
LEADING_NOISE = " \t\f\v\"'"
TRAILING_NOISE = "\"',\\"
BASE64_LINE = re.compile(r"[A-Za-z0-9+/]+={0,2}")
# Base64, PGP CRC line, armour or PEM header, or blank.
CONTINUES_WALK = re.compile(BASE64_LINE.pattern + r"|=[A-Za-z0-9+/]{4}|[A-Za-z][A-Za-z0-9-]*: .*|")


class SecretMatch(NamedTuple):
    start: int
    end: int
    kind: str


def _exact_matches(text: str, value: str) -> Iterator[SecretMatch]:
    start = text.find(value)
    while start != -1:
        yield SecretMatch(start, start + len(value), LOADED_SECRET_KIND)
        start = text.find(value, start + 1)


def _armoured_blocks(text: str) -> Iterator[SecretMatch]:
    """PEM, OpenSSH and PGP blocks, from BEGIN to the matching END or the end of the text."""
    covered = 0
    for begin in BEGIN_KEY.finditer(text):
        if covered == len(text):
            return
        marker = f"-----END {begin[1]}-----"
        found = text.find(marker, begin.end())
        covered = len(text) if found == -1 else found + len(marker)
        yield SecretMatch(begin.start(), covered, PRIVATE_KEY_KIND)


def _putty_blocks(text: str) -> Iterator[SecretMatch]:
    """PuTTY key files, through the Private-MAC line or to the end of the text."""
    covered = 0
    for begin in PUTTY_BEGIN.finditer(text):
        if covered == len(text):
            return
        mac = PUTTY_END.search(text, begin.end())
        covered = mac.end() if mac else len(text)
        yield SecretMatch(begin.start(), covered, PRIVATE_KEY_KIND)


def _normalise(line: str) -> str:
    """Strip what a diff or a JSON or YAML string adds around a line."""
    line = line.rstrip()
    if line.startswith(DIFF_MARKERS):
        line = line[1:]
    return line.lstrip(LEADING_NOISE).rstrip(TRAILING_NOISE)


def _quoted_key_offset(line: str) -> int | None:
    """Offset of base64 that follows a string's opening quote, as on a JSON value's first line."""
    quote = max(line.rfind('"'), line.rfind("'"))
    tail = line[quote + 1 :].rstrip().rstrip(TRAILING_NOISE)
    return quote + 1 if quote >= 0 and BASE64_LINE.fullmatch(tail) else None


def _walk_back(text: str, lines: Sequence[tuple[int, int]], end_line: int, floor: int) -> int:
    """Where redaction starts for the END marker on `end_line`.

    `floor` is the previous such line: its own span covers everything above, so stopping there
    and merging gives the same result and keeps the total work linear.
    """
    start = lines[end_line][0]
    lowest = max(floor, end_line - WALK_BACK_LIMIT)
    for line_start, line_end in reversed(lines[lowest:end_line]):
        line = text[line_start:line_end]
        content = _normalise(line)
        if not CONTINUES_WALK.fullmatch(content):
            quoted = _quoted_key_offset(line)
            return start if quoted is None else line_start + quoted
        if content:  # blank lines at the top of the run are given back
            start = line_start
    return start


def _line_spans(text: str) -> list[tuple[int, int]]:
    breaks = [found.span() for found in LINE_BREAK.finditer(text)]
    starts = [0, *(end for _, end in breaks)]
    ends = [*(start for start, _ in breaks), len(text)]
    return list(zip(starts, ends, strict=True))


def _orphan_end_markers(text: str, blocks: Sequence[SecretMatch]) -> list[re.Match[str]]:
    """END markers outside every block that has a beginning."""
    covered = _merge_overlaps(sorted(blocks))
    starts = [block.start for block in covered]
    orphans = []
    for end in END_KEY.finditer(text):
        index = bisect_right(starts, end.start()) - 1
        if index < 0 or end.start() >= covered[index].end:
            orphans.append(end)
    return orphans


def _headless_blocks(text: str, blocks: Sequence[SecretMatch]) -> Iterator[SecretMatch]:
    """Key tails whose BEGIN marker was cut off."""
    orphans = _orphan_end_markers(text, blocks)
    if not orphans:
        return
    lines = _line_spans(text)
    line_starts = [start for start, _ in lines]
    # One walk per line: the last marker on it covers the others.
    last_end_by_line = {bisect_right(line_starts, end.start()) - 1: end.end() for end in orphans}
    floor = 0
    for end_line, marker_end in last_end_by_line.items():
        start = _walk_back(text, lines, end_line, floor)
        yield SecretMatch(start, marker_end, PRIVATE_KEY_KIND)
        floor = end_line


def _private_key_matches(text: str) -> list[SecretMatch]:
    blocks = [*_armoured_blocks(text), *_putty_blocks(text)]
    return [*blocks, *_headless_blocks(text, blocks)]


def find_secrets(text: str, secrets: Sequence[str]) -> list[SecretMatch]:
    """Every pattern and loaded-value match in the original text, in text order."""
    matches = [
        SecretMatch(found.start(), found.end(), kind)
        for kind, pattern in PATTERNS
        for found in pattern.finditer(text)
    ]
    matches.extend(_private_key_matches(text))
    for value in secrets:
        if len(value) >= MIN_SECRET_CHARS:
            matches.extend(_exact_matches(text, value))
    return sorted(matches, key=lambda match: (match.start, -match.end))


def _merge_overlaps(matches: Sequence[SecretMatch]) -> list[SecretMatch]:
    """Join overlapping matches so no part of any secret survives replacement."""
    merged: list[SecretMatch] = []
    for match in matches:
        if merged and match.start < merged[-1].end:
            last = merged[-1]
            merged[-1] = last._replace(end=max(last.end, match.end))
        else:
            merged.append(match)
    return merged


def redact(text: str, secrets: Sequence[str]) -> str:
    """Replace each secret with `[REDACTED:<kind>]`.

    Call it on the complete original string, before any truncation, excerpting, rendering or
    encoding, so that a cut can never split a private key into unrecognised pieces.
    """
    pieces: list[str] = []
    done = 0
    for match in _merge_overlaps(find_secrets(text, secrets)):
        pieces += (text[done : match.start], f"[REDACTED:{match.kind}]")
        done = match.end
    return "".join(pieces) + text[done:]
