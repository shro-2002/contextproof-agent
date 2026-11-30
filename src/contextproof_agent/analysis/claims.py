"""Claim tokens with their character spans (LLD section 5.1).

Pure functions over untrusted entry text; every scan is linear (T14). P0 kinds: `path`,
`command`, `script` (package.json), `version` (node) and `dependency` (manifest lookup).
"""

import re
from bisect import bisect_right
from collections.abc import Collection, Iterator
from operator import itemgetter

from contextproof_agent.domain.models import ClaimToken, Entry

MAX_TOKENS_PER_ENTRY = 12
MAX_COMMAND_CHARS = 200
TOKEN_KINDS = ("path", "command", "script", "version", "dependency")  # extraction order

KNOWN_EXTENSIONS = "md|py|ts|tsx|js|jsx|json|ya?ml|toml|sh|go|rs|java|rb|cfg|ini|lock|txt"
SLASHED_PATH = re.compile(r"(?<![\w/.-])(?:\.{0,2}/)?[\w.-]+(?:/[\w.-]+)+/?")
# Anchored at the start of a run, so leading dots stay and no position is scanned twice.
NAMED_FILE = re.compile(rf"(?<![\w.-])[\w.-]+\.(?:{KNOWN_EXTENSIONS})\b")
KNOWN_FILE_END = re.compile(rf"\.(?:{KNOWN_EXTENSIONS})$")
TRAILING_PUNCTUATION = ".,;:)"
WORD_RUN = re.compile(r"\S+")
BACKTICKS = re.compile(r"`+")
FENCE_CLOSE = re.compile(r"\s*(?:`{3,}|~{3,})\s*")
NODE_VERSION = re.compile(
    r"\b(?:node|node\.js)\s*v?(\d+(?:\.\d+){0,2})\b", re.IGNORECASE | re.ASCII
)
COMMAND_WORDS = frozenset({
    "npm", "pnpm", "yarn", "npx", "bun", "make", "just", "uv", "pip", "poetry", "python",
    "pytest", "go", "cargo", "docker", "bash", "sh", "mvn", "gradle", "ruff", "tox", "nox",
})  # fmt: skip
RUN_TOOLS = frozenset({"npm", "pnpm", "yarn", "bun"})  # `<tool> run X` names a script
NPM_SHORTCUTS = frozenset({"test", "start"})  # npm runs these scripts without `run`
# `<tool> X` also runs binaries, so X is a script only if a package.json has that key.
BARE_SCRIPT_TOOLS = frozenset({"pnpm", "yarn"})
SCRIPT_NAME = re.compile(r"(?!-)[\w:./@+-]+")
COMMAND_TERMINATORS = ";&|)"

Span = tuple[int, int]
Found = Iterator[tuple[str, str, Span]]  # kind, value, span in the entry text


class ClaimTokenWithSpans(ClaimToken):
    """A claim token plus every place it occurs; the repair builder replaces those spans."""

    spans: tuple[Span, ...]


def _code_ranges(entry: Entry) -> list[Span]:
    """Where the entry is code: all of a code block, else its inline code spans."""
    if entry.kind == "code_block":
        return [(0, len(entry.text))]
    return list(_code_spans(entry.text))


def _is_within(ranges: list[Span], start: int, end: int) -> bool:
    index = bisect_right(ranges, start, key=itemgetter(0)) - 1
    return index >= 0 and end <= ranges[index][1]


def _is_bare_path(value: str) -> bool:
    """Outside code, neither `Node.js` nor `and/or` may read as a path."""
    if "/" not in value:
        return False
    return value.endswith("/") or value.startswith(".") or bool(KNOWN_FILE_END.search(value))


def _path_candidates(text: str) -> list[Span]:
    """Slashed paths, and file names that are not part of one, in text order."""
    slashed = [match.span() for match in SLASHED_PATH.finditer(text)]
    following = 0  # first slashed path that does not end before the current name
    named = []
    for match in NAMED_FILE.finditer(text):
        while following < len(slashed) and slashed[following][1] <= match.start():
            following += 1
        # A file name inside a slashed path is part of that path, not a second token.
        if following == len(slashed) or match.start() < slashed[following][0]:
            named.append(match.span())
    return sorted(slashed + named)


def _paths(entry: Entry) -> Found:
    # URLs are blanked in place, so the spans of everything else do not move.
    clean = WORD_RUN.sub(lambda run: " " * len(run[0]) if "://" in run[0] else run[0], entry.text)
    code = _code_ranges(entry)
    for start, end in _path_candidates(clean):
        value = clean[start:end].rstrip(TRAILING_PUNCTUATION)
        # `@types/node` is a package scope, never a path.
        if not value.strip("./") or clean[start - 1 : start] == "@":
            continue
        end = start + len(value)
        if _is_bare_path(value) or _is_within(code, start, end):
            yield "path", value, (start, end)


def _code_spans(text: str) -> Iterator[Span]:
    """Content of inline code spans: a backtick run closed by the next run of equal length."""
    runs = [match.span() for match in BACKTICKS.finditer(text)]
    same_length: dict[int, list[int]] = {}
    for index in reversed(range(len(runs))):
        same_length.setdefault(runs[index][1] - runs[index][0], []).append(index)
    index = 0
    while index < len(runs):
        start, end = runs[index]
        later = same_length[end - start]
        while later and later[-1] <= index:
            later.pop()
        if later:
            closer = later.pop()
            yield end, runs[closer][0]
            index = closer
        index += 1


def _code_block_lines(text: str) -> Iterator[Span]:
    """Every line between the fences."""
    lines = text.split("\n")
    body = lines[1:-1] if len(lines) > 1 and FENCE_CLOSE.fullmatch(lines[-1]) else lines[1:]
    offset = len(lines[0]) + 1
    for line in body:
        yield offset, offset + len(line)
        offset += len(line) + 1


def _trimmed(text: str, span: Span) -> Span:
    start, end = span
    start += len(text[start:end]) - len(text[start:end].lstrip())
    return start, start + len(text[start:end].rstrip())


def _is_command(command: str) -> bool:
    words = command.split(maxsplit=1)
    return bool(words) and (words[0] in COMMAND_WORDS or words[0].startswith("./"))


def _commands(entry: Entry) -> Iterator[Span]:
    if entry.kind == "code_block":
        spans = (_trimmed(entry.text, span) for span in _code_block_lines(entry.text))
        yield from (span for span in spans if span[0] < span[1])
        return
    for span in _code_spans(entry.text):
        start, end = _trimmed(entry.text, span)
        if _is_command(entry.text[start:end]):
            yield start, end


def _script_position(tool: str, second: str, script_names: Collection[str]) -> int | None:
    """Which word of a command is a package.json script name, if any."""
    if second == "run":
        return 2 if tool in RUN_TOOLS else None
    if tool == "npm":
        return 1 if second in NPM_SHORTCUTS else None
    return 1 if tool in BARE_SCRIPT_TOOLS and second in script_names else None


def _script(command: str, offset: int, script_names: Collection[str]) -> Found:
    words = list(WORD_RUN.finditer(command))[:3]
    if len(words) < 2:
        return
    second = words[1][0].rstrip(COMMAND_TERMINATORS)
    position = _script_position(words[0][0], second, script_names)
    if position is None or position >= len(words):
        return
    value = words[position][0].rstrip(COMMAND_TERMINATORS)
    if SCRIPT_NAME.fullmatch(value):
        start = offset + words[position].start()
        yield "script", value, (start, start + len(value))


def _commands_and_scripts(entry: Entry, script_names: Collection[str]) -> Found:
    for start, end in _commands(entry):
        value = entry.text[start:end][:MAX_COMMAND_CHARS]
        yield "command", value, (start, start + len(value))
        yield from _script(entry.text[start:end], start, script_names)


def _versions(text: str) -> Found:
    for match in NODE_VERSION.finditer(text):
        yield "version", f"node={match[1]}", match.span(1)


def _dependencies(entry: Entry, names: Collection[str]) -> Found:
    if entry.kind == "code_block":
        return
    for span in _code_spans(entry.text):
        start, end = _trimmed(entry.text, span)
        if entry.text[start:end] in names:
            yield "dependency", entry.text[start:end], (start, end)


def extract_claims(
    entry: Entry, manifest_names: Collection[str] = (), script_names: Collection[str] = ()
) -> list[ClaimTokenWithSpans]:
    """At most 12 tokens, by kind then position, one per `(kind, value)` with all its spans.

    `dependency` tokens and the `script` of a bare `pnpm X` or `yarn X` are lookups: pass
    the package.json dependency names and script keys of either version.
    """
    found = (
        *_paths(entry),
        *_commands_and_scripts(entry, script_names),
        *_versions(entry.text),
        *_dependencies(entry, manifest_names),
    )
    spans: dict[tuple[str, str], list[Span]] = {}
    for kind, value, span in sorted(found, key=lambda item: TOKEN_KINDS.index(item[0])):
        spans.setdefault((kind, value), []).append(span)
    return [
        ClaimTokenWithSpans(kind=kind, value=value, spans=tuple(places))
        for (kind, value), places in list(spans.items())[:MAX_TOKENS_PER_ENTRY]
    ]
