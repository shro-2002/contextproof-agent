"""Instruction discovery and entry extraction (LLD sections 2 and 3.1).

Pure functions over untrusted repository text: linear line scanning, no filesystem
access and no markdown library.
"""

import hashlib
import re
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from typing import Literal

from contextproof_agent.domain.models import Entry, FrozenModel

INSTRUCTION_BASENAMES = frozenset({"AGENTS.md", "CLAUDE.md"})
COPILOT_INSTRUCTIONS_PATH = ".github/copilot-instructions.md"
INSTRUCTION_FILE_NAMES = INSTRUCTION_BASENAMES | {"copilot-instructions.md"}
SKIPPED_DIRECTORIES = frozenset({"node_modules", "vendor", ".git", "third_party"})
MAX_INSTRUCTION_FILES = 20
MAX_FILE_BYTES = 200 * 1024
MAX_ENTRY_CHARS = 2_000
MAX_ENTRIES_PER_FILE = 2_000
MAX_ENTRIES_PER_VERSION = 5_000  # applied by the EXTRACTING stage
ENTRY_ID_CHARS = 12
BYTE_ORDER_MARK = chr(0xFEFF)
PARAGRAPH_INDENT = -1  # every non-blank line is "deeper" than a paragraph's first line

# T18: matched against the whole path; ".." segments and leading "/" or "-" are refused too.
SAFE_PATH = re.compile(r"[\w./-]+")
HEADING = re.compile(r"^(#{1,6})\s+(.+)$")
BULLET = re.compile(r"^\s*([-*+]|\d+[.)])\s+")
# A fence may open on a bullet line. A backtick later on the line means inline code.
FENCE_OPEN = re.compile(r"^\s*(?:(?:[-*+]|\d+[.)])\s+)?(`{3,}(?=[^`]*$)|~{3,})")
# Curly apostrophes and quotes (U+2018, U+2019, U+201C, U+201D) read as ASCII.
TYPOGRAPHIC_QUOTES = str.maketrans("\u2018\u2019\u201c\u201d", "''\"\"")
NORMATIVE_UPPER_CASE = re.compile(
    r"\b(MUST|MUST NOT|SHALL|SHALL NOT|NEVER|ALWAYS|REQUIRED|DO NOT|DON'T)\b"
)
NORMATIVE_ANY_CASE = re.compile(
    r"(?i)\b(never|always|must not|do not|don't|forbidden|not allowed|required to"
    r"|only use|no direct)\b"
)

EntryKind = Literal["bullet", "paragraph", "code_block"]


class ExtractionResult(FrozenModel):
    entries: tuple[Entry, ...]
    truncated: bool  # not read in full: size cap or entry limit
    too_long: tuple[str, ...]  # "path:first-last" of blocks over MAX_ENTRY_CHARS


@dataclass(frozen=True)
class _Block:
    kind: EntryKind
    heading_path: tuple[str, ...]
    start: int  # 0-based
    end: int  # exclusive
    is_open_fence: bool = False


class _EntryIds:
    """LLD section 2 step 7: content hash, with `#n` for repeats within one file."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._issued: set[str] = set()
        self._next_suffix: dict[str, int] = {}

    def issue(self, text: str) -> str:
        normalized = " ".join(text.split())
        suffix = self._next_suffix.get(normalized, 0)
        # Looping covers text that itself ends in "#n" and so imitates a suffix.
        while True:
            tail = f"#{suffix}" if suffix else ""
            source = f"{self._path}\n{normalized}{tail}".encode(errors="replace")
            entry_id = f"ent_{hashlib.sha256(source).hexdigest()[:ENTRY_ID_CHARS]}"
            suffix += 1
            if entry_id not in self._issued:
                break
        self._next_suffix[normalized] = suffix
        self._issued.add(entry_id)
        return entry_id


def _is_safe_path(path: str) -> bool:
    if path.startswith(("/", "-")) or ".." in path.split("/"):
        return False
    return SAFE_PATH.fullmatch(path) is not None


def _is_instruction_file(path: str) -> bool:
    *directories, name = path.split("/")
    if not _is_safe_path(path) or SKIPPED_DIRECTORIES.intersection(directories):
        return False
    return name in INSTRUCTION_BASENAMES or path == COPILOT_INSTRUCTIONS_PATH


def is_rejected_instruction_path(path: str) -> bool:
    """An instruction file name on a path T18 refuses: reported as incomplete, never read."""
    *directories, name = path.split("/")
    if _is_safe_path(path) or SKIPPED_DIRECTORIES.intersection(directories):
        return False
    return name in INSTRUCTION_FILE_NAMES


def discover_instruction_files(paths: Sequence[str]) -> list[str]:
    """Instruction files among repository paths, sorted and capped."""
    found = sorted({path for path in paths if _is_instruction_file(path)})
    return found[:MAX_INSTRUCTION_FILES]


def is_normative(text: str) -> bool:
    """LLD section 3.1: wrapped and curly-quoted phrases match too."""
    plain = " ".join(text.translate(TYPOGRAPHIC_QUOTES).split())
    return bool(NORMATIVE_UPPER_CASE.search(plain) or NORMATIVE_ANY_CASE.search(plain))


def _read_lines(text: str) -> tuple[list[str], bool]:
    """Capped, LF-normalised lines. Lone surrogates are replaced so output serialises."""
    raw = text.encode(errors="replace")
    capped = raw[:MAX_FILE_BYTES].decode(errors="ignore")
    # Not splitlines(): form feeds and U+2028 must not shift line numbers.
    return capped.replace("\r\n", "\n").split("\n"), len(raw) > MAX_FILE_BYTES


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _starts_block(line: str) -> bool:
    if not line.strip():
        return True
    return any(pattern.match(line) for pattern in (HEADING, FENCE_OPEN, BULLET))


def _read_fence(lines: Sequence[str], start: int, fence: str) -> tuple[int, bool]:
    """End of a fenced block, and whether it is still open."""
    for index in range(start + 1, len(lines)):
        stripped = lines[index].strip()
        if stripped.startswith(fence) and not stripped.strip(fence[0]):
            return index + 1, False
    end = len(lines)  # unterminated: runs to the last non-blank line
    while not lines[end - 1].strip():
        end -= 1
    return end, True


def _run_end(lines: Sequence[str], start: int, indent: int) -> int:
    """End of a bullet's continuation lines, or of a paragraph."""
    end = start + 1
    while end < len(lines) and _indent(lines[end]) > indent and not _starts_block(lines[end]):
        end += 1
    return end


def _read_block(lines: Sequence[str], start: int) -> tuple[EntryKind, int, bool]:
    """Kind, end and open-fence flag of the block starting at `start`."""
    line = lines[start]
    if fence := FENCE_OPEN.match(line):
        return "code_block", *_read_fence(lines, start, fence[1])
    if BULLET.match(line):
        return "bullet", _run_end(lines, start, _indent(line)), False
    return "paragraph", _run_end(lines, start, PARAGRAPH_INDENT), False


def _scan(lines: Sequence[str]) -> Iterator[_Block]:
    headings: list[tuple[int, str]] = []
    start = 0
    while start < len(lines):
        end = start + 1
        if heading := HEADING.match(lines[start]):
            level = len(heading[1])
            headings = [item for item in headings if item[0] < level]
            headings.append((level, heading[2].strip()))
        elif lines[start].strip():
            kind, end, is_open = _read_block(lines, start)
            heading_path = tuple(title for _, title in headings)
            yield _Block(kind, heading_path, start, end, is_open)
        start = end


def _entry(path: str, text: str, block: _Block, entry_id: str) -> Entry:
    return Entry(
        entry_id=entry_id, file=path, heading_path=block.heading_path, kind=block.kind,
        text=text, line_start=block.start + 1, line_end=block.end,
        normative=is_normative(text), protected=False, policy_rule_id=None, edited_in_pr=False,
    )  # fmt: skip


def _reaches_cut(lines: Sequence[str], block: _Block) -> bool:
    """Whether the size cap may have split this block (LLD section 2.2).

    The last line of a truncated file is incomplete, so it may not settle where the
    bullet or paragraph before it ends: a blank line says nothing yet, and what looks
    like a backtick fence becomes inline code if another backtick follows. Every other
    block start stays one however the line continues.
    """
    last = len(lines) - 1
    if block.is_open_fence or block.end > last:
        return True
    if block.kind == "code_block" or block.end < last:
        return False
    cut_line = lines[last].lstrip()
    return not cut_line or cut_line.startswith("`")


def extract_entries(path: str, text: str) -> ExtractionResult:
    """Split one instruction file into entries; `text` of each is a verbatim line block."""
    lines, truncated = _read_lines(text)
    # A byte order mark must not hide a first-line heading; entry text keeps it.
    shapes = [lines[0].removeprefix(BYTE_ORDER_MARK), *lines[1:]]
    ids = _EntryIds(path)
    entries: list[Entry] = []
    too_long: list[str] = []
    is_capped = False
    for block in _scan(shapes):
        if len(entries) == MAX_ENTRIES_PER_FILE:
            is_capped = True  # no further lines are read (LLD section 2.2)
            break
        if truncated and _reaches_cut(shapes, block):
            continue
        body = "\n".join(lines[block.start : block.end])
        if len(body) > MAX_ENTRY_CHARS:
            too_long.append(f"{path}:{block.start + 1}-{block.end}")
        else:
            entries.append(_entry(path, body, block, ids.issue(body)))
    return ExtractionResult(
        entries=tuple(entries), truncated=truncated or is_capped, too_long=tuple(too_long)
    )


def mark_edited_in_pr(
    base_entries: Sequence[Entry], head_entries: Sequence[Entry], modified_paths: Collection[str]
) -> list[Entry]:
    """Set `edited_in_pr` on base entries absent at head in a file the PR modified."""
    modified = set(modified_paths)
    head_ids = {entry.entry_id for entry in head_entries}
    return [
        entry.model_copy(update={"edited_in_pr": True})
        if entry.file in modified and entry.entry_id not in head_ids
        else entry
        for entry in base_entries
    ]


def new_head_entries(
    base_entries: Sequence[Entry], head_entries: Sequence[Entry], modified_paths: Collection[str]
) -> list[Entry]:
    """Added or reworded head entries of modified files (LLD section 2.1), in file order."""
    modified = set(modified_paths)
    base_ids = {entry.entry_id for entry in base_entries}
    return [e for e in head_entries if e.file in modified and e.entry_id not in base_ids]
