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
# Real line ends, and the escaped forms found inside JSON or YAML strings. The backslash count
# is bounded: an unbounded run takes quadratic time on untrusted input.
LINE_BREAK = re.compile(r"\r\n?|\n|(?:\\{1,4}r)?\\{1,4}n")
# A line above an END marker whose BEGIN was cut off: optional diff prefix, then base64 of at
# least 16 characters, or a PEM encryption header.
KEY_MATERIAL_LINE = re.compile(
    r"[+\- ]?[ \t]*(?:[A-Za-z0-9+/=]{16,}|(?:Proc-Type|DEK-Info): [A-Za-z0-9,\-]+)[ \t]*"
)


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


def _key_material_start(text: str, line_starts: list[int], marker_position: int) -> int:
    """Where the run of key-material lines directly above the END marker's line begins."""
    index = bisect_right(line_starts, marker_position) - 1
    while index > 0:
        previous = line_starts[index - 1]
        line_break = LINE_BREAK.search(text, previous)
        if not KEY_MATERIAL_LINE.fullmatch(text, previous, line_break.start()):
            break
        index -= 1
    return line_starts[index]


def _headless_blocks(text: str, blocks: Sequence[SecretMatch]) -> Iterator[SecretMatch]:
    """Key tails whose BEGIN marker was cut off."""
    orphans = [
        end
        for end in END_KEY.finditer(text)
        if not any(block.start <= end.start() < block.end for block in blocks)
    ]
    if not orphans:
        return
    line_starts = [0, *(found.end() for found in LINE_BREAK.finditer(text))]
    for end in orphans:
        start = _key_material_start(text, line_starts, end.start())
        yield SecretMatch(start, end.end(), PRIVATE_KEY_KIND)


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
