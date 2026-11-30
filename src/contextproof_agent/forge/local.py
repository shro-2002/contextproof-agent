"""LocalForge: an operator-created git repository that behaves like a forge (LLD 4 and 14.2).

Reads come from git objects only, writes are plumbing commits, and pull requests,
comments and statuses are rows in the `local_*` tables. No working tree is touched.
"""

import re
import sqlite3
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Literal, NamedTuple

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.actions.scope import BRANCH_PATTERN
from contextproof_agent.analysis.instructions import (
    discover_instruction_files,
    is_rejected_instruction_path,
)
from contextproof_agent.domain.errors import (
    ForgeNotFound,
    ForgePermanentError,
    ForgeRetryableError,
    PolicyViolation,
)
from contextproof_agent.domain.models import ChangedFile, RepoRef, Snapshot, Trigger
from contextproof_agent.forge.diff_excerpt import PatchInfo, build_diff_excerpt, is_omitted
from contextproof_agent.gitutil import DIFF_FLAGS, ensure_safe_ref, run_git
from contextproof_agent.policy.registry import load_policy
from contextproof_agent.store.db import Database

POLICY_PATH = ".contextproof/policy.yml"
REGULAR_MODES = frozenset({b"100644", b"100755"})
MAX_BLOB_BYTES = 1024 * 1024
MAX_CHANGED_FILES = 3_000
CONFLICT = 422
ZERO_OID = "0" * 40
SHA = re.compile(r"[0-9a-f]{40}")
WRITABLE_BRANCH = re.compile(r"contextproof/[\w./-]+")
BINARY_PATCH = re.compile(r"^(Binary files |GIT binary patch)", re.MULTILINE)
STATUS_NAMES = {"A": "added", "C": "added", "D": "removed", "R": "renamed"}
GIT_ENV = {"GIT_LITERAL_PATHSPECS": "1", "GIT_NO_REPLACE_OBJECTS": "1"}

OPEN_PR = (
    "SELECT pr_number FROM local_pull_requests"
    " WHERE repo = ? AND head = ? AND state = 'open' ORDER BY pr_number"
)
# Reconciliation must never adopt a pull request somebody else opened.
OPEN_AGENT_PR = (
    "SELECT pr_number, head, base FROM local_pull_requests"
    " WHERE repo = ? AND head = ? AND base = ? AND state = 'open' AND opened_by = 'agent'"
    " ORDER BY pr_number"
)
OPEN_HEADS = (
    "SELECT pr_number, head, base FROM local_pull_requests"
    " WHERE repo = ? AND state = 'open' ORDER BY pr_number"
)
PR_HEAD = "SELECT head FROM local_pull_requests WHERE repo = ? AND pr_number = ?"
INSERT_PR = (
    "INSERT INTO local_pull_requests (repo, head, base, title, body, opened_by, created_at)"
    " VALUES (?, ?, ?, ?, ?, 'agent', ?)"
)
UPSERT_COMMENT = (
    "INSERT INTO local_comments (repo, pr_number, marker, body, updated_at)"
    " VALUES (?, ?, ?, ?, ?) ON CONFLICT (repo, pr_number, marker)"
    " DO UPDATE SET body = excluded.body, updated_at = excluded.updated_at RETURNING comment_id"
)
FIND_COMMENT = (
    "SELECT comment_id, body FROM local_comments WHERE repo = ? AND pr_number = ? AND marker = ?"
)
UPSERT_STATUS = (
    "INSERT INTO local_statuses (repo, sha, context, state, description, updated_at)"
    " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (repo, sha, context) DO UPDATE SET"
    " state = excluded.state, description = excluded.description,"
    " updated_at = excluded.updated_at"
)
FIND_STATUS = (
    "SELECT state, description FROM local_statuses WHERE repo = ? AND sha = ? AND context = ?"
)


class Blob(NamedTuple):
    mode: str
    oid: str
    size: int


class Tree(NamedTuple):
    files: dict[str, Blob]  # regular blobs only
    dropped: set[str]  # symlinks and submodules


# (commit sha, tree) of the merge base and of the head
Sides = tuple[tuple[str, Tree], tuple[str, Tree]]


def is_repo_root(path: Path) -> bool:
    """Without this, `git -C` would silently use a repository further up."""
    return (path / ".git").exists() or (path / "HEAD").is_file()


def _is_instruction_path(path: str) -> bool:
    """Uncapped, unsafe names included: EXTRACTING reports what it does not read."""
    return bool(discover_instruction_files([path])) or is_rejected_instruction_path(path)


def _parse_changes(output: bytes) -> tuple[ChangedFile, ...]:
    fields = iter(output.decode(errors="replace").split("\0")[:-1])
    changes = []
    for code in fields:
        status = STATUS_NAMES.get(code[0], "modified")
        previous = next(fields) if code[0] in "RC" else None
        path = next(fields)
        previous = previous if status == "renamed" else None
        changes.append(ChangedFile(path=path, status=status, previous_path=previous))
    return tuple(changes)


class LocalForge:
    name: Literal["local"] = "local"

    def __init__(
        self, db: Database, repo_dirs: Mapping[str, Path], inflight: InFlightRegistry
    ) -> None:
        self._db = db
        self._repo_dirs = dict(repo_dirs)
        self._inflight = inflight

    def _root(self, repo: RepoRef) -> Path:
        root = self._repo_dirs.get(repo.full_name)
        if root is None or not is_repo_root(root):
            raise ForgeNotFound(f"unknown local repository {repo.full_name}")
        return root

    async def _git(
        self, root: Path, *args: str, input: bytes | None = None, index: str | None = None
    ) -> bytes:
        env = GIT_ENV | ({"GIT_INDEX_FILE": index} if index else {})
        call = run_git(args, repo_dir=root, input=input, extra_env=env)
        try:
            return await self._inflight.run("git", call, label=args[0])
        except TimeoutError as err:
            raise ForgeRetryableError(f"git {args[0]} timed out") from err

    async def _line(self, root: Path, *args: str, **kwargs: object) -> str:
        return (await self._git(root, *args, **kwargs)).decode().strip()

    async def _commit(self, root: Path, ref: str) -> str:
        spec = f"{ensure_safe_ref(ref)}^{{commit}}"
        try:
            return await self._line(root, "rev-parse", "--verify", "--end-of-options", spec)
        except ForgePermanentError as err:
            raise ForgeNotFound(f"unknown ref {ref!r}") from err

    async def _tree(self, root: Path, sha: str) -> Tree:
        output = await self._git(root, "ls-tree", "-r", "-z", "-l", "--full-tree", sha)
        tree = Tree({}, set())
        for record in output.split(b"\0")[:-1]:
            meta, _, raw_path = record.partition(b"\t")
            mode, _kind, oid, size = meta.split()
            path = raw_path.decode(errors="replace")
            if mode in REGULAR_MODES:
                tree.files[path] = Blob(mode.decode(), oid.decode(), int(size))
            else:
                tree.dropped.add(path)
        return tree

    async def _texts(
        self, root: Path, tree: Tree, paths: Iterable[str], oversized: set[str]
    ) -> dict[str, str]:
        """Contents of the paths present in `tree`; those over the limit go to `oversized`."""
        texts = {}
        # ponytail: every instruction file is held in memory; cap the total if repositories
        # with thousands of them appear.
        for path in sorted(set(paths) & tree.files.keys()):
            blob = tree.files[path]
            if blob.size > MAX_BLOB_BYTES:
                oversized.add(path)
                continue
            content = await self._git(root, "cat-file", "blob", blob.oid)
            texts[path] = content.decode(errors="replace")
        return texts

    async def _changes(self, root: Path, base: str, head: str, renames: str) -> tuple:
        flags = ("--name-status", "-z", "--ignore-submodules=none", renames)
        return _parse_changes(await self._git(root, "diff", *DIFF_FLAGS, *flags, base, head))

    async def _patch(self, root: Path, change: ChangedFile, sides: Sides) -> PatchInfo:
        (base, old), (head, new) = sides
        previous = change.previous_path or change.path
        blobs = (old.files.get(previous), new.files.get(change.path))
        size = max((blob.size for blob in blobs if blob), default=0)
        is_linked = previous in old.dropped or change.path in new.dropped
        if is_linked or is_omitted(change.path, size):
            return PatchInfo(path=change.path, patch=None, file_bytes=size)
        flags = (*DIFF_FLAGS, "--find-renames=50%", "--unified=3")
        paths = dict.fromkeys((previous, change.path))
        output = await self._git(root, "diff", *flags, base, head, "--", *paths)
        text = output.decode(errors="replace")
        patch = None if BINARY_PATCH.search(text) else text
        return PatchInfo(path=change.path, patch=patch, file_bytes=size)

    async def _instruction_files(
        self, root: Path, tree: Tree, oversized: set[str]
    ) -> dict[str, str]:
        return await self._texts(root, tree, filter(_is_instruction_path, tree.files), oversized)

    async def _excerpt(
        self,
        root: Path,
        changes: Sequence[ChangedFile],
        sides: Sides,
        base_files: Mapping[str, str],
        head_files: Mapping[str, str],
        max_chars: int,
    ) -> tuple[str, bool]:
        patches = [await self._patch(root, change, sides) for change in changes]
        instructions = {*base_files, *head_files}
        return build_diff_excerpt(patches, instructions, tuple(base_files.values()), max_chars)

    async def snapshot(self, trigger: Trigger, *, max_diff_chars: int) -> Snapshot:
        root = self._root(trigger.repo)
        head = await self._commit(root, trigger.head_sha)
        base = await self._commit(root, trigger.base_sha)
        merge_base = await self._line(root, "merge-base", base, head)
        tip = await self._commit(root, f"refs/heads/{trigger.default_branch}")
        old, new, default = [await self._tree(root, sha) for sha in (merge_base, head, tip)]
        changes = await self._changes(root, merge_base, head, "--find-renames=50%")
        oversized: set[str] = set()
        base_files = await self._instruction_files(root, old, oversized)
        head_files = await self._instruction_files(root, new, oversized)
        policy = (await self._texts(root, default, [POLICY_PATH], oversized)).get(POLICY_PATH)
        targets = [rule.file for rule in load_policy(policy).rules]
        target_files = await self._texts(root, default, targets, oversized)
        too_large = len(changes) > MAX_CHANGED_FILES
        excerpt, truncated = "", True
        if not too_large:
            sides = ((merge_base, old), (head, new))
            excerpt, truncated = await self._excerpt(
                root, changes, sides, base_files, head_files, max_diff_chars
            )
        return Snapshot(
            trigger=trigger, merge_base_sha=merge_base, default_branch_sha=tip,
            changed_files=changes, changeset_too_large=too_large,
            diff_excerpt=excerpt, diff_truncated=truncated,
            instruction_files_base=base_files, instruction_files_head=head_files,
            policy_file=policy, policy_target_files=target_files,
            skipped_non_regular=len(old.dropped | new.dropped | default.dropped),
            oversized_files=tuple(sorted(oversized)),
        )  # fmt: skip

    async def read_file(self, repo: RepoRef, path: str, ref: str) -> str | None:
        root = self._root(repo)
        tree = await self._tree(root, await self._commit(root, ref))
        return (await self._texts(root, tree, [path], set())).get(path)

    async def list_tree(self, repo: RepoRef, ref: str) -> tuple[str, ...]:
        root = self._root(repo)
        return tuple(sorted((await self._tree(root, await self._commit(root, ref))).files))

    async def get_ref_sha(self, repo: RepoRef, branch: str) -> str | None:
        name = f"refs/heads/{ensure_safe_ref(branch)}"
        # `for-each-ref` also matches by prefix and glob, so compare the full name.
        listing = "--format=%(objectname) %(refname)"
        output = await self._line(self._root(repo), "for-each-ref", listing, name)
        found = (line.partition(" ") for line in output.splitlines())
        return next((sha for sha, _, ref in found if ref == name), None)

    async def get_commit(self, repo: RepoRef, sha: str) -> tuple[tuple[str, ...], str]:
        root = self._root(repo)
        commit = await self._git(root, "cat-file", "commit", await self._commit(root, sha))
        header = commit.partition(b"\n\n")[0].decode(errors="replace").splitlines()
        fields = [line.partition(" ") for line in header]
        parents = tuple(value for key, _, value in fields if key == "parent")
        return parents, next(value for key, _, value in fields if key == "tree")

    async def compare_paths(
        self, repo: RepoRef, base_sha: str, head_sha: str
    ) -> tuple[tuple[ChangedFile, ...], bool]:
        root = self._root(repo)
        for ref in (base_sha, head_sha):  # both checked before git runs
            ensure_safe_ref(ref)
        base, head = await self._commit(root, base_sha), await self._commit(root, head_sha)
        return await self._changes(root, base, head, "--no-renames"), False

    async def _row(self, query: str, *values: object) -> sqlite3.Row | None:
        return await self._db.read(lambda conn: conn.execute(query, values).fetchone())

    def _url(self, repo: RepoRef, pr_number: int) -> str:
        return f"local://{repo.full_name}/pull/{pr_number}"

    async def get_pr_head_sha(self, repo: RepoRef, pr_number: int) -> str:
        row = await self._row(PR_HEAD, repo.full_name, pr_number)
        sha = await self.get_ref_sha(repo, row["head"]) if row else None
        if sha is None:
            raise ForgeNotFound(f"no pull request {pr_number} with a head branch")
        return sha

    async def _is_merged(self, repo: RepoRef, head: str, base: str) -> bool:
        """A plain `git merge` closes a local pull request: its head is reachable from its
        base. A missing branch proves nothing, so the pull request stays open."""
        head_sha = await self.get_ref_sha(repo, head)
        base_sha = await self.get_ref_sha(repo, base)
        if head_sha is None or base_sha is None:
            return False
        # ponytail: squash and rebase merges leave the head unreachable and so stay open;
        # record a merge state if the local forge ever offers them.
        unmerged = ("rev-list", "--count", f"{base_sha}..{head_sha}")
        return await self._line(self._root(repo), *unmerged) == "0"

    async def _open_rows(self, query: str, *values: str) -> list[sqlite3.Row]:
        return await self._db.read(lambda conn: conn.execute(query, values).fetchall())

    async def _unmerged_urls(self, repo: RepoRef, rows: Iterable[sqlite3.Row]) -> tuple[str, ...]:
        return tuple(
            [
                self._url(repo, row["pr_number"])
                for row in rows
                if not await self._is_merged(repo, row["head"], row["base"])
            ]
        )

    async def find_open_pr_by_head(self, repo: RepoRef, head_branch: str, base: str) -> str | None:
        rows = await self._open_rows(OPEN_AGENT_PR, repo.full_name, head_branch, base)
        return next(iter(await self._unmerged_urls(repo, rows)), None)

    async def find_open_prs_by_head_prefix(self, repo: RepoRef, prefix: str) -> tuple[str, ...]:
        """Local heads always belong to `repo`; only exact repair branches count."""
        rows = [
            row
            for row in await self._open_rows(OPEN_HEADS, repo.full_name)
            if row["head"].startswith(prefix) and BRANCH_PATTERN.fullmatch(row["head"])
        ]
        return await self._unmerged_urls(repo, rows)

    async def find_comment_by_marker(
        self, repo: RepoRef, pr_number: int, marker: str
    ) -> tuple[str, str] | None:
        row = await self._row(FIND_COMMENT, repo.full_name, pr_number, marker)
        return (str(row["comment_id"]), row["body"]) if row else None

    async def get_status(self, repo: RepoRef, sha: str, context: str) -> tuple[str, str] | None:
        row = await self._row(FIND_STATUS, repo.full_name, sha, context)
        return (row["state"], row["description"]) if row else None

    async def _require_utf8(self, root: Path, path: str, blob: Blob) -> None:
        """Reads decode with replacement, so rewriting another encoding would corrupt it."""
        content = await self._git(root, "cat-file", "blob", blob.oid)
        try:
            content.decode()
        except UnicodeDecodeError as err:
            raise PolicyViolation("file is not UTF-8", paths=[path]) from err

    async def _write_tree(self, root: Path, base: str, files: dict[str, str], index: str) -> str:
        """The base tree with `files` replaced, built in a throwaway index."""
        tree = await self._tree(root, base)
        if outside := sorted(files.keys() - tree.files.keys()):
            raise PolicyViolation("only existing regular files can be written", paths=outside)
        await self._git(root, "read-tree", base, index=index)
        for path, text in files.items():
            await self._require_utf8(root, path, tree.files[path])
            store = ("hash-object", "-w", "--no-filters", "--stdin")
            oid = await self._line(root, *store, input=text.encode())
            entry = f"{tree.files[path].mode},{oid},{path}"
            await self._git(root, "update-index", "--cacheinfo", entry, index=index)
        return await self._line(root, "write-tree", index=index)

    async def create_repair_branch(
        self, repo: RepoRef, branch: str, base_sha: str, files: dict[str, str], message: str
    ) -> str:
        if not WRITABLE_BRANCH.fullmatch(branch) or ".." in branch:
            raise PolicyViolation("only contextproof/* branches can be written", ref=branch)
        if not SHA.fullmatch(base_sha):
            raise PolicyViolation("base must be a full commit sha", ref=base_sha)
        root = self._root(repo)
        base = await self._commit(root, base_sha)
        with tempfile.TemporaryDirectory(prefix="cpa-index-") as scratch:
            tree = await self._write_tree(root, base, files, str(Path(scratch) / "index"))
        commit = await self._line(
            root, "commit-tree", tree, "-p", base, "-F", "-", input=message.encode()
        )
        try:  # compare-and-swap: the zero oid means "only if the ref does not exist"
            await self._git(root, "update-ref", f"refs/heads/{branch}", commit, ZERO_OID)
        except ForgePermanentError as err:
            if await self.get_ref_sha(repo, branch) is None:
                raise
            raise ForgePermanentError(f"branch {branch} exists", status=CONFLICT) from err
        return commit

    async def open_pull_request(
        self, repo: RepoRef, head: str, base: str, title: str, body: str
    ) -> str:
        self._root(repo)
        name = repo.full_name
        row = (name, head, base, title, body, self._db.now())

        def insert(conn: sqlite3.Connection) -> int:
            if conn.execute(OPEN_PR, (name, head)).fetchone():
                raise ForgePermanentError(f"a pull request for {head} exists", status=CONFLICT)
            return conn.execute(INSERT_PR, row).lastrowid

        return self._url(repo, await self._db.write(insert))

    async def upsert_comment(self, repo: RepoRef, pr_number: int, marker: str, body: str) -> str:
        self._root(repo)
        row = (repo.full_name, pr_number, marker, body, self._db.now())
        stored = await self._db.write(lambda conn: conn.execute(UPSERT_COMMENT, row).fetchone())
        return str(stored["comment_id"])

    async def set_status(
        self,
        repo: RepoRef,
        sha: str,
        context: str,
        state: Literal["success", "failure", "pending", "error"],
        description: str,
    ) -> None:
        self._root(repo)
        row = (repo.full_name, sha, context, state, description, self._db.now())
        await self._db.write(lambda conn: conn.execute(UPSERT_STATUS, row).close())
