"""Deterministic evidence, replacement values and the entry cap (LLD sections 5.2-5.5, 12).

Facts come only from forge trees, changed paths and manifests (T03). Paths are compared as
strings, never resolved on a filesystem (T18), and a malformed manifest counts as absent.
"""

import asyncio
import json
import re
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from functools import cached_property

from contextproof_agent.analysis.claims import ClaimTokenWithSpans, extract_claims
from contextproof_agent.analysis.instructions import SAFE_PATH
from contextproof_agent.domain.models import (
    ChangedFile,
    Entry,
    Evidence,
    EvidenceBundle,
    EvidenceKind,
    RepoRef,
    Snapshot,
)
from contextproof_agent.forge.base import ForgePort

MAX_FILE_READS = 200
MAX_HEAD_ENTRIES = 20
MAX_VERSION_CHARS = 100
MAX_WORKSPACE_PATTERNS = 100
MAX_NAME_CHARS = 200  # workspace patterns and new script names
MISSING_PATH_FLAG = "DETERMINISTIC_PATH_MISSING"
MANIFEST = "package.json"
NODE_VERSION_SOURCES = (".nvmrc", ".node-version", MANIFEST)
DEPENDENCY_SECTIONS = ("dependencies", "devDependencies")
EXISTS, MISSING = "exists", "missing"
DEFINED, UNDEFINED = "defined", "undefined"
PRESENT, ABSENT = "present", "absent"
UNDECLARED = "undeclared"
NOT_READ = "n/a"  # the read budget was spent
UNTOUCHED = "untouched"
TOUCHED_PREFIX = "touched:"
# Evidence values that show an asserted fact stopped holding (LLD section 5.5).
STALE_PAIRS = {
    EvidenceKind.PATH_EXISTS: (EXISTS, MISSING),
    EvidenceKind.SCRIPT_EXISTS: (DEFINED, UNDEFINED),
    EvidenceKind.DEPENDENCY_DECLARED: (PRESENT, ABSENT),
}
HEAD_FACTS = {kind: before for kind, (before, _) in STALE_PAIRS.items()}
EXACT_VERSION = re.compile(r"\d+(?:\.\d+){0,2}", re.ASCII)
# A new script name is written into an instruction file: no spaces, shell syntax, links or mentions.
SAFE_SCRIPT = re.compile(r"(?!-)[\w:.-]+")


def _parents(path: str) -> Iterator[str]:
    while "/" in path:
        path = path.rpartition("/")[0]
        yield path


def _section(manifest: dict, key: str) -> dict:
    value = manifest.get(key)
    return value if isinstance(value, dict) else {}


def _parse_manifest(text: str) -> dict:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return {}  # malformed manifests are treated as absent (T15)
    return data if isinstance(data, dict) else {}


@dataclass
class _Version:
    """What one commit declares: its tree and its root and workspace manifests."""

    sha: str
    blobs: frozenset[str]
    blobs_under: Counter[str]  # directory -> blobs below it, at any depth
    manifests: dict[str, dict] = field(default_factory=dict)
    is_partial: bool = False  # some manifest was not read

    def has(self, path: str) -> bool:
        return path in self.blobs or path in self.blobs_under

    def scripts(self, manifest_path: str) -> dict:
        return _section(self.manifests.get(manifest_path, {}), "scripts")

    @cached_property
    def dependency_names(self) -> frozenset[str]:
        """Read only after every manifest is loaded."""
        return frozenset(
            name
            for manifest in self.manifests.values()
            for section in DEPENDENCY_SECTIONS
            for name in _section(manifest, section)
        )

    @cached_property
    def script_names(self) -> frozenset[str]:
        """Read only after every manifest is loaded."""
        return frozenset(name for path in self.manifests for name in self.scripts(path))

    def script_state(self, name: str) -> str:
        if name in self.script_names:
            return DEFINED
        return NOT_READ if self.is_partial else UNDEFINED

    def dependency_state(self, name: str) -> str:
        if name in self.dependency_names:
            return PRESENT
        return NOT_READ if self.is_partial else ABSENT


class _Reader:
    """Forge reads cached by `(ref, path)` under one budget per run."""

    def __init__(self, forge: ForgePort, repo: RepoRef, max_reads: int) -> None:
        self.forge = forge
        self.repo = repo
        self._reads_left = max_reads
        self._cache: dict[tuple[str, str], str | None] = {}

    async def read(self, version: _Version, path: str) -> tuple[str | None, bool]:
        """`(text, was_read)`; absent files cost nothing."""
        if path not in version.blobs:
            return None, True
        key = (version.sha, path)
        if key not in self._cache:
            if self._reads_left <= 0:
                return None, False
            self._reads_left -= 1
            self._cache[key] = await self.forge.read_file(self.repo, path, version.sha)
        return self._cache[key], True


def _matches_workspace(directory: str, pattern: str) -> bool:
    """Segment-wise glob, linear in both: `*` stays in a segment, `**` spans any number."""
    parts = directory.split("/")
    reached = {0}
    for wanted in pattern.removeprefix("./").strip("/").split("/"):
        if wanted == "**":
            reached = set(range(min(reached, default=len(parts) + 1), len(parts) + 1))
        else:
            reached = {i + 1 for i in reached if i < len(parts) and fnmatchcase(parts[i], wanted)}
    return len(parts) in reached


def _workspace_manifests(root: dict, blobs: frozenset[str]) -> list[str]:
    listed = root.get("workspaces")
    if isinstance(listed, dict):
        listed = listed.get("packages")
    if not isinstance(listed, list):
        return []
    names = (i for i in listed if isinstance(i, str) and len(i) <= MAX_NAME_CHARS)
    patterns = list(names)[:MAX_WORKSPACE_PATTERNS]
    suffix = f"/{MANIFEST}"
    return sorted(
        path
        for path in blobs
        if path.endswith(suffix)
        and "node_modules" not in path.split("/")
        and any(_matches_workspace(path.removesuffix(suffix), p) for p in patterns)
    )


async def _load_manifest(reader: _Reader, version: _Version, path: str) -> None:
    text, was_read = await reader.read(version, path)
    version.is_partial |= not was_read
    if text is not None:
        version.manifests[path] = _parse_manifest(text)


async def _load_version(reader: _Reader, sha: str) -> _Version:
    blobs = frozenset(await reader.forge.list_tree(reader.repo, sha))
    blobs_under = Counter(parent for path in blobs for parent in _parents(path))
    version = _Version(sha, blobs, blobs_under)
    await _load_manifest(reader, version, MANIFEST)
    for path in _workspace_manifests(version.manifests.get(MANIFEST, {}), blobs):
        await _load_manifest(reader, version, path)
    return version


class _Changes:
    """The changed files, indexed once so that each token is a dictionary lookup."""

    def __init__(self, changed_files: Sequence[ChangedFile]) -> None:
        self.touched: dict[str, str] = {}  # path or parent directory -> status
        self.renamed: dict[str, str] = {}  # old file path -> new file path
        self.under: dict[str, list[ChangedFile]] = {}  # old directory -> its changes
        for change in changed_files:
            for path in filter(None, (change.path, change.previous_path)):
                for covered in (path, *_parents(path)):
                    self.touched.setdefault(covered, change.status)
            if change.status == "renamed" and change.previous_path:
                self.renamed[change.previous_path] = change.path
            for parent in _parents(change.previous_path or change.path):
                self.under.setdefault(parent, []).append(change)


def _directory_target(changes: Sequence[ChangedFile], old: str) -> str | None:
    """The one directory every change under `old` was renamed to, keeping its sub-path."""
    targets = set()
    for change in changes:
        if change.status != "renamed" or change.previous_path is None:
            return None
        suffix = change.previous_path[len(old) :]
        if not change.path.endswith(suffix):
            return None
        targets.add(change.path.removesuffix(suffix))
    return targets.pop() if len(targets) == 1 else None


def _bare(token: str) -> str:
    while token.startswith("./"):
        token = token.removeprefix("./")
    return token.rstrip("/")


@dataclass(frozen=True)
class _Row:
    """An evidence row before it has an id."""

    kind: EvidenceKind
    base_value: str
    head_value: str
    changed: bool
    detail: str


def _fact(kind: EvidenceKind, base_value: str, head_value: str) -> _Row:
    is_known = NOT_READ not in (base_value, head_value)
    detail = f"{base_value} at merge base, {head_value} at head"
    return _Row(kind, base_value, head_value, is_known and base_value != head_value, detail)


def _renamed_row(kind: EvidenceKind, old: str, new: str, detail: str = "") -> _Row:
    return _Row(kind, old, new, True, detail or f"renamed to {new}")


async def _node_version(
    reader: _Reader, version: _Version, preferred: str | None
) -> tuple[str, str | None]:
    """`(declared value, source file)`; `preferred` is where the merge base declared it."""
    sources = [preferred] if preferred else []
    for source in (*sources, *NODE_VERSION_SOURCES):
        text, was_read = await reader.read(version, source)
        if not was_read:
            return NOT_READ, None
        if text is None:
            continue
        if source == MANIFEST:
            value = _section(_parse_manifest(text), "engines").get("node")
        else:
            lines = (line.strip() for line in text.splitlines())
            value = next((line for line in lines if line and not line.startswith("#")), None)
        if isinstance(value, str) and value.strip():
            return value.strip()[:MAX_VERSION_CHARS], source
    return UNDECLARED, None


@dataclass
class _Checks:
    reader: _Reader
    base: _Version
    head: _Version
    changes: _Changes
    # Same answer for every entry, so worked out once (T14: large inputs, many tokens).
    renames: dict[str, _Row | None] = field(default_factory=dict)
    node_versions: tuple[str, str] | None = None

    @cached_property
    def added_scripts(self) -> dict[tuple[str, str], list[str]]:
        """`(manifest, command)` -> script names that exist at head only."""
        added: dict[tuple[str, str], list[str]] = {}
        for path in self.base.manifests:
            before = self.base.scripts(path)
            for new, command in self.head.scripts(path).items():
                if new not in before and len(new) <= MAX_NAME_CHARS and isinstance(command, str):
                    added.setdefault((path, command), []).append(new)
        return added

    def _renamed_script(self, name: str) -> str | None:
        """The single new name with the identical command in every manifest that had `name`."""
        targets = set()
        for path in self.base.manifests:
            before = self.base.scripts(path)
            if name not in before:
                continue
            command = before[name]
            same = self.added_scripts.get((path, command), []) if isinstance(command, str) else []
            if len(same) != 1:
                return None
            targets.add(same[0])
        return targets.pop() if len(targets) == 1 else None

    async def rows(self, entry: Entry, token: ClaimTokenWithSpans) -> list[_Row]:
        """The checks of one token, in kind order; commands have none of their own."""
        match token.kind:
            case "path":
                return self._path(entry.file, token.value)
            case "script":
                return self._script(token.value)
            case "version":
                return [_fact(EvidenceKind.VERSION_DECLARED, *await self._node_pair())]
            case "dependency":
                states = (v.dependency_state(token.value) for v in (self.base, self.head))
                return [_fact(EvidenceKind.DEPENDENCY_DECLARED, *states)]
        return []

    async def _node_pair(self) -> tuple[str, str]:
        if self.node_versions is None:
            base_value, source = await _node_version(self.reader, self.base, None)
            head_value, _ = await _node_version(self.reader, self.head, source)
            self.node_versions = (base_value, head_value)
        return self.node_versions

    def _path(self, entry_file: str, token: str) -> list[_Row]:
        bare = _bare(token)
        folder = entry_file.rpartition("/")[0]
        candidates = [bare, f"{folder}/{bare}"] if folder else [bare]
        states = (
            EXISTS if any(version.has(c) for c in candidates) else MISSING
            for version in (self.base, self.head)
        )
        status = next(
            (self.changes.touched[c] for c in candidates if c in self.changes.touched), ""
        )
        touched = f"{TOUCHED_PREFIX}{status}" if status else UNTOUCHED
        rows = [_fact(EvidenceKind.PATH_EXISTS, *states)]
        if renamed := next(filter(None, map(self._cached_rename, candidates)), None):
            rows.append(renamed)
        return [*rows, _Row(EvidenceKind.FILE_TOUCHED, "", touched, False, touched)]

    def _cached_rename(self, old: str) -> _Row | None:
        if old not in self.renames:
            self.renames[old] = self._rename(old)
        return self.renames[old]

    def _rename(self, old: str) -> _Row | None:
        if new := self.changes.renamed.get(old):
            return _renamed_row(EvidenceKind.PATH_RENAMED, old, new)
        # A directory moved only if it existed and no blob is left under it at head (C4).
        if old not in self.base.blobs_under or old in self.head.blobs_under:
            return None
        moved = self.changes.under.get(old, [])
        target = _directory_target(moved, old)
        if not target or not self._has_only_moved_files(target, moved):
            return None
        detail = f"{len(moved)} files moved to {target}"
        return _renamed_row(EvidenceKind.PATH_RENAMED, old, target, detail)

    def _has_only_moved_files(self, target: str, moved: Sequence[ChangedFile]) -> bool:
        """Whether `target` is new and holds nothing at head but the moved files.

        Otherwise an exception written for the old folder would widen to other code.
        """
        if target in self.base.blobs_under:
            return False
        arrived = {change.path for change in moved} & self.head.blobs
        return bool(arrived) and self.head.blobs_under[target] == len(arrived)

    def _script(self, name: str) -> list[_Row]:
        states = (self.base.script_state(name), self.head.script_state(name))
        rows = [_fact(EvidenceKind.SCRIPT_EXISTS, *states)]
        if states == (DEFINED, UNDEFINED) and (new := self._renamed_script(name)):
            rows.append(_renamed_row(EvidenceKind.SCRIPT_RENAMED, name, new))
        return rows


async def _run_checks(checks: _Checks, entries: Sequence[Entry]) -> list[Evidence]:
    """Rows with ids in (entry, token, kind) order."""
    names = checks.base.dependency_names | checks.head.dependency_names
    scripts = checks.base.script_names | checks.head.script_names
    claims = await asyncio.to_thread(
        lambda: [extract_claims(entry, names, scripts) for entry in entries]
    )
    found: list[tuple[str, str, _Row]] = []
    for entry, tokens in zip(entries, claims, strict=True):
        for token in tokens:
            rows = await checks.rows(entry, token)
            found.extend((entry.entry_id, token.value, row) for row in rows)
        await asyncio.sleep(0)  # keep the kill-switch watcher running
    return [
        Evidence(evidence_id=f"E{number}", entry_id=entry_id, subject=subject, **vars(row))
        for number, (entry_id, subject, row) in enumerate(found, 1)
    ]


def _missing_path_flags(
    entries: Sequence[Entry], evidence: Sequence[Evidence]
) -> dict[str, tuple[str, ...]]:
    """LLD section 5.3: a base entry names a path that vanished with no rename."""
    base_ids = {entry.entry_id for entry in entries}
    renamed = {
        (row.entry_id, row.subject) for row in evidence if row.kind == EvidenceKind.PATH_RENAMED
    }
    return {
        row.entry_id: (MISSING_PATH_FLAG,)
        for row in evidence
        if row.entry_id in base_ids
        and row.kind == EvidenceKind.PATH_EXISTS
        and _is_stale(row)
        and (row.entry_id, row.subject) not in renamed
    }


async def collect_evidence(
    snapshot: Snapshot,
    entries: Sequence[Entry],
    forge: ForgePort,
    *,
    max_entries: int,
    max_reads: int = MAX_FILE_READS,
    head_entries: Sequence[Entry] = (),
) -> EvidenceBundle:
    """Evidence for every base entry, then for up to 20 new head entries (LLD section 2.1)."""
    reader = _Reader(forge, snapshot.trigger.repo, max_reads)
    base = await _load_version(reader, snapshot.merge_base_sha)
    head = await _load_version(reader, snapshot.trigger.head_sha)
    checks = _Checks(reader, base, head, _Changes(snapshot.changed_files))
    evidence = await _run_checks(checks, [*entries, *head_entries[:MAX_HEAD_ENTRIES]])
    # An unprotected entry the PR edited is judged by code, not by the model (C2).
    eligible = [entry for entry in entries if entry.protected or not entry.edited_in_pr]
    evaluated, capped = apply_entry_cap(eligible, evidence, max_entries)
    return EvidenceBundle(
        evidence=tuple(evidence),
        evaluated_entry_ids=tuple(evaluated),
        capped_count=capped,
        deterministic_flags=_missing_path_flags(entries, evidence),
    )


def apply_entry_cap(
    entries: Sequence[Entry], evidence: Sequence[Evidence], max_entries: int, too_long: int = 0
) -> tuple[list[str], int]:
    """Ids to evaluate, in file order, and how many entries are left out (LLD section 12)."""
    changed = {row.entry_id for row in evidence if row.changed}
    touched = {
        row.entry_id
        for row in evidence
        if row.kind == EvidenceKind.FILE_TOUCHED and row.head_value.startswith(TOUCHED_PREFIX)
    }

    def priority(index: int) -> tuple[bool, bool, bool, bool, int]:
        entry = entries[index]
        return (
            not entry.protected,
            entry.entry_id not in changed,
            entry.entry_id not in touched,
            not entry.normative,
            index,
        )

    kept = sorted(sorted(range(len(entries)), key=priority)[:max_entries])
    return [entries[index].entry_id for index in kept], len(entries) - len(kept) + too_long


def _written_parts(subject: str) -> list[str]:
    """Version components the entry wrote, from a `node=18.1` subject."""
    return subject.partition("=")[2].split(".")


def _declared_parts(declared: str) -> list[str]:
    value = declared.removeprefix("v")
    return value.split(".") if EXACT_VERSION.fullmatch(value) else []


def _agrees(declared: str, subject: str) -> bool:
    """An exact declared version equal to the written one at the written precision."""
    written = _written_parts(subject)
    return _declared_parts(declared)[: len(written)] == written


def _is_stale(row: Evidence) -> bool:
    if row.kind == EvidenceKind.VERSION_DECLARED:
        # The entry asserted the merge-base version, and head no longer satisfies it (C4).
        asserted = _agrees(row.base_value, row.subject)
        return row.changed and asserted and not _agrees(row.head_value, row.subject)
    return (row.base_value, row.head_value) == STALE_PAIRS.get(row.kind)


def _path_replacement(row: Evidence) -> str | None:
    token = row.subject
    # Empty, or the instruction file's directory when the token was resolved against it.
    folder = row.base_value.removesuffix(_bare(token))
    target = row.head_value.removeprefix(folder)
    # The target is a file name chosen by the PR author, so it must look like a path.
    is_safe = SAFE_PATH.fullmatch(target) and not target.startswith(("/", "-"))
    if not row.head_value.startswith(folder) or not is_safe or ".." in target.split("/"):
        return None
    lead = "./" if token.startswith("./") else ""
    tail = "/" if token.endswith("/") else ""
    return f"{lead}{target}{tail}"


def _row_replacement(row: Evidence, evidence: Sequence[Evidence]) -> str | None:
    match row.kind:
        case EvidenceKind.PATH_RENAMED:
            # A file recreated at the old path is not stale, so it keeps its name.
            vanished = any(
                other.kind == EvidenceKind.PATH_EXISTS
                and other.subject == row.subject
                and _is_stale(other)
                for other in evidence
            )
            return _path_replacement(row) if vanished else None
        case EvidenceKind.SCRIPT_RENAMED:
            return row.head_value if SAFE_SCRIPT.fullmatch(row.head_value) else None
        case EvidenceKind.VERSION_DECLARED if _is_stale(row):
            parts = _declared_parts(row.head_value)[: len(_written_parts(row.subject))]
            return ".".join(parts) or None
    return None


def replacement_value(evidence: Sequence[Evidence], token: str) -> str | None:
    """The only text a repair may put in place of `token`, from one entry's rows (LLD 5.4).

    Rows of several entries give nothing: another entry must never supply a replacement.
    """
    if len({row.entry_id for row in evidence}) > 1:
        return None
    found = {
        _row_replacement(row, evidence) for row in evidence if row.subject == token and row.changed
    }
    found.discard(None)
    return found.pop() if len(found) == 1 else None


def deterministic_replacements(bundle: EvidenceBundle) -> dict[str, dict[str, str]]:
    """Entry id -> token -> replacement, only where the entry asserted the merge-base fact."""
    by_entry: dict[str, list[Evidence]] = {}
    for row in bundle.evidence:
        by_entry.setdefault(row.entry_id, []).append(row)
    replacements = {}
    for entry_id, rows in by_entry.items():
        found = {row.subject: replacement_value(rows, row.subject) for row in rows}
        if usable := {token: value for token, value in found.items() if value is not None}:
            replacements[entry_id] = usable
    return replacements


def deterministic_stale_tokens(entry: Entry, evidence: Sequence[Evidence]) -> set[str]:
    """Claim tokens that code proves stale (LLD section 5.5)."""
    return {row.subject for row in evidence if row.entry_id == entry.entry_id and _is_stale(row)}


def _holds_at_head(row: Evidence) -> bool:
    """False only for a fact head disproves; what cannot be checked is not a failure."""
    if row.head_value == NOT_READ:
        return True
    if row.kind == EvidenceKind.VERSION_DECLARED:
        # A range or a missing declaration cannot be compared with the written version.
        return not _declared_parts(row.head_value) or _agrees(row.head_value, row.subject)
    return row.head_value == HEAD_FACTS.get(row.kind, row.head_value)


def head_fact_failures(head_entry: Entry, evidence: Sequence[Evidence]) -> list[str]:
    """Ids of the rows showing that a new head entry names something head lacks (LLD 2.1)."""
    return [
        row.evidence_id
        for row in evidence
        if row.entry_id == head_entry.entry_id and not _holds_at_head(row)
    ]
