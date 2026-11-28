"""Secret redaction (LOW_LEVEL_DESIGN section 9; THREAT_MODEL T08).

ponytail: known token shapes plus exact loaded values only; no entropy detection and no
decoding of encoded secrets.
"""

import re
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
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("slack_token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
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


def find_secrets(text: str, secrets: Sequence[str]) -> list[SecretMatch]:
    """Every pattern and loaded-value match in the original text, in text order."""
    matches = [
        SecretMatch(found.start(), found.end(), kind)
        for kind, pattern in PATTERNS
        for found in pattern.finditer(text)
    ]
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
    """Replace each secret with `[REDACTED:<kind>]`."""
    pieces: list[str] = []
    done = 0
    for match in _merge_overlaps(find_secrets(text, secrets)):
        pieces += (text[done : match.start], f"[REDACTED:{match.kind}]")
        done = match.end
    return "".join(pieces) + text[done:]
