"""Outbound scan and inert rendering (LOW_LEVEL_DESIGN section 9; THREAT_MODEL T16)."""

import re
from collections.abc import Sequence

from contextproof_agent.security.redact import find_secrets

BACKTICK_RUN = re.compile(r"`+")
SPACED_CONTROLS = "\n\r\t"
UNPRINTABLE_REPLACEMENT = "?"
# cmark-gfm ignores a fence longer than 80 backticks, so content runs stop one short of that.
MAX_BACKTICK_RUN = 79
OVERLONG_BACKTICK_RUN = re.compile(f"`{{{MAX_BACKTICK_RUN + 1},}}")


def scan_outbound(text: str, secrets: Sequence[str]) -> list[str]:
    """Kinds of secret found in `text`, never the values. Empty means clean."""
    # Also scan what a table cell displays, so a value containing `|` cannot hide behind `\|`.
    forms = (text, text.replace("\\|", "|"))
    matches = [match for form in forms for match in find_secrets(form, secrets)]
    return list(dict.fromkeys(match.kind for match in matches))


def _visible(char: str) -> str:
    if char in SPACED_CONTROLS:
        return " "
    # isprintable() is False for control, format (zero-width, bidi), surrogate, private-use,
    # unassigned and non-ASCII space characters.
    return char if char.isprintable() else UNPRINTABLE_REPLACEMENT


def _truncate(text: str, max_chars: int) -> str:
    """Cut at `max_chars`, or earlier so that no part of a secret-shaped token is left over."""
    cut = max_chars
    # Latest start first: moving the cut back can then only enter an earlier match.
    for match in reversed(find_secrets(text, ())):
        if match.start < cut < match.end:
            cut = match.start
    return text[:cut]


def code_span(text: str, max_chars: int | None = None) -> str:
    """Render an untrusted fragment as one inline code span.

    GitHub neither mentions, links nor renders HTML inside a code span. `max_chars` limits the
    source text; loaded secret values are unknown here, so redact them before calling. `|` is
    always escaped: an unescaped pipe in a table cell splits the span, and the caller does not
    say whether the result goes into a table. Backtick runs over 79 are shortened.
    """
    if max_chars is not None:
        if max_chars < 0:
            raise ValueError("max_chars must not be negative")
        text = _truncate(text, max_chars)
    content = "".join(map(_visible, text)).replace("|", "\\|") or " "
    content = OVERLONG_BACKTICK_RUN.sub("`" * MAX_BACKTICK_RUN, content)
    longest_run = max(map(len, BACKTICK_RUN.findall(content)), default=0)
    fence = "`" * (longest_run + 1)
    if content.startswith("`") or content.endswith("`"):
        content = f" {content} "
    return f"{fence}{content}{fence}"
