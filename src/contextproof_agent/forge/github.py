"""GitHubForge: one repository on GitHub, through the REST calls of API_CONTRACTS section 7.

All HTTP goes through the egress client. Every response is validated before use, no error
carries a response body, a header or the token, and nothing is retried here.
"""

import asyncio
import base64
import logging
import time
from collections.abc import AsyncIterator, Collection, Iterable, Mapping, Sequence
from functools import cache
from itertools import chain
from typing import Any, Literal, NamedTuple
from urllib.parse import quote

from pydantic import BaseModel, NonNegativeInt, StrictInt, TypeAdapter, ValidationError

from contextproof_agent.actions.scope import BRANCH_PATTERN
from contextproof_agent.analysis.instructions import (
    discover_instruction_files,
    is_rejected_instruction_path,
)
from contextproof_agent.domain.errors import (
    ContextProofError,
    ForgeError,
    ForgeNotFound,
    ForgePermanentError,
    ForgeRetryableError,
    PolicyViolation,
)
from contextproof_agent.domain.models import ChangedFile, RepoRef, Sha, Snapshot, Trigger
from contextproof_agent.forge.diff_excerpt import PatchInfo, build_diff_excerpt
from contextproof_agent.forge.local import (
    MAX_BLOB_BYTES,
    MAX_CHANGED_FILES,
    POLICY_PATH,
    SHA,
    WRITABLE_BRANCH,
    Blob,
    Tree,
)
from contextproof_agent.gitutil import ensure_safe_ref
from contextproof_agent.policy.registry import load_policy
from contextproof_agent.security.egress import EgressClient

API_BASE = "https://api.github.com"
HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "contextproof-agent",
}
PAGE_SIZE = 100
MAX_PAGES = 30
COMPARE_FILE_LIMIT = 300  # GitHub lists no more than this for one comparison
MAX_DESCRIPTION_CHARS = 140
CACHED_TREES = 8
REGULAR_MODES = frozenset({"100644", "100755"})
SECONDARY_LIMIT_MARKS = ("secondary rate limit", "abuse detection")
FileStatus = Literal[
    "added", "removed", "modified", "renamed", "copied", "changed", "unchanged"]  # fmt: skip
STATUS_NAMES = {"added": "added", "copied": "added", "removed": "removed", "renamed": "renamed"}

logger = logging.getLogger(__name__)


# The fields read from each response; anything else GitHub sends is ignored.
class _Object(BaseModel):
    sha: Sha


class _Ref(BaseModel):
    ref: str
    object: _Object


class _Repo(BaseModel):
    full_name: str


class _Head(BaseModel):
    ref: str
    sha: Sha
    repo: _Repo | None  # null once a fork is deleted


class _User(BaseModel):
    id: StrictInt


class _Authored(BaseModel):
    user: _User | None  # null for a deleted account


class _Link(BaseModel):
    html_url: str


class _Pull(_Link):
    head: _Head


class _PullDetail(_Pull):
    changed_files: NonNegativeInt


class _Base(BaseModel):
    ref: str


class _ListedPull(_Pull, _Authored):
    base: _Base


class _File(BaseModel):
    filename: str
    status: FileStatus
    previous_filename: str | None = None
    patch: str | None = None


class _MergeBase(BaseModel):
    merge_base_commit: _Object


class _Comparison(BaseModel):
    files: tuple[_File, ...]


class _TreeEntry(BaseModel):
    path: str
    mode: str
    type: str
    sha: Sha
    size: NonNegativeInt | None = None


class _TreeListing(BaseModel):
    tree: tuple[_TreeEntry, ...]
    truncated: bool


class _Content(BaseModel):
    type: Literal["file"]
    path: str
    sha: Sha
    encoding: Literal["base64"]
    content: str


class _Commit(BaseModel):
    parents: tuple[_Object, ...]
    tree: _Object


class _Id(BaseModel):
    id: int


class _Comment(_Id, _Authored):
    body: str | None


class _Status(BaseModel):
    context: str
    state: str
    description: str | None


class _Version(NamedTuple):
    sha: str
    tree: Tree


class _Found(NamedTuple):
    """What one snapshot has read so far."""

    oversized: set[str]
    texts: dict[str, str]  # blob sha -> text, so an unchanged file is fetched once


@cache
def _adapter(shape: Any) -> TypeAdapter:
    return TypeAdapter(shape)


def _seconds(value: str | None) -> float | None:
    return float(value) if value and value.isdecimal() else None


def _retry_after(headers: Mapping[str, str]) -> float | None:
    if (delay := _seconds(headers.get("retry-after"))) is not None:
        return delay
    reset = _seconds(headers.get("x-ratelimit-reset"))
    if headers.get("x-ratelimit-remaining") != "0" or reset is None:
        return None
    return max(0.0, reset - time.time())


def _is_rate_limited(response: Any) -> bool:
    headers = response.headers
    if headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers:
        return True
    body = response.text.lower()
    return any(mark in body for mark in SECONDARY_LIMIT_MARKS)


def _error(method: str, response: Any) -> ForgeError:
    """COMPONENT_DESIGN C5. The body is never quoted: it is untrusted and may echo secrets."""
    status = response.status_code
    message = f"GitHub {method} returned {status}"
    if status == 404:
        return ForgeNotFound(message, status=status)
    if status == 429 or status >= 500 or (status == 403 and _is_rate_limited(response)):
        delay = _retry_after(response.headers)
        return ForgeRetryableError(message, status=status, retry_after_s=delay)
    return ForgePermanentError(message, status=status)


def _root(repo: RepoRef) -> str:
    if {repo.owner, repo.name} & {".", ".."}:
        raise ForgePermanentError("unsafe repository name")
    return f"/repos/{repo.owner}/{repo.name}"


def _quoted(path: str) -> str:
    """A repository path or ref as URL path segments (T18)."""
    # Dot segments are resolved by the HTTP client and would reach another endpoint.
    if any(part in {"", ".", ".."} for part in path.split("/")):
        raise ForgePermanentError("unsafe path or ref")
    return quote(path, safe="/")


def _full(sha: str) -> str:
    if not SHA.fullmatch(sha):
        raise ForgePermanentError("a full commit sha is required")
    return sha


def _parse_tree(entries: Iterable[_TreeEntry]) -> Tree:
    tree = Tree({}, set())
    for entry in entries:
        if entry.mode in REGULAR_MODES:
            if entry.size is None:
                raise ForgePermanentError("GitHub returned a malformed tree")
            tree.files[entry.path] = Blob(entry.mode, entry.sha, entry.size)
        elif entry.type != "tree":  # symlinks and submodules; directories are not files
            tree.dropped.add(entry.path)
    return tree


def _is_instruction_path(path: str) -> bool:
    """Uncapped, unsafe names included: EXTRACTING reports what it does not read."""
    return bool(discover_instruction_files([path])) or is_rejected_instruction_path(path)


def _change(file: _File) -> ChangedFile:
    status = STATUS_NAMES.get(file.status, "modified")
    previous = file.previous_filename if status == "renamed" else None
    if status == "renamed" and previous is None:
        raise ForgePermanentError("GitHub returned a rename without its old path")
    return ChangedFile(path=file.filename, status=status, previous_path=previous)


def _without_rename(file: _File) -> tuple[ChangedFile, ...]:
    change = _change(file)
    if change.status != "renamed":
        return (change,)
    removed = ChangedFile(path=change.previous_path, status="removed", previous_path=None)
    return removed, ChangedFile(path=change.path, status="added", previous_path=None)


def _printable(path: str) -> str:
    return "".join(character if character.isprintable() else "?" for character in path)


def _headed(file: _File, previous: str) -> str:
    """GitHub patches start at the first hunk; add the file header git would write."""
    old, new = _printable(previous), _printable(file.filename)
    before = "/dev/null" if file.status == "added" else f"a/{old}"
    after = "/dev/null" if file.status == "removed" else f"b/{new}"
    return f"diff --git a/{old} b/{new}\n--- {before}\n+++ {after}\n{file.patch}\n"


def _patch(file: _File, old: Tree, new: Tree) -> PatchInfo:
    previous = file.previous_filename or file.filename
    blobs = (old.files.get(previous), new.files.get(file.filename))
    size = max((blob.size for blob in blobs if blob), default=0)
    is_linked = previous in old.dropped or file.filename in new.dropped
    patch = None if is_linked or file.patch is None else _headed(file, previous)
    return PatchInfo(path=file.filename, patch=patch, file_bytes=size)


def _excerpt(
    patches: Sequence[PatchInfo], fields: Mapping[str, Any], max_chars: int
) -> tuple[str, bool]:
    base, head = fields["instruction_files_base"], fields["instruction_files_head"]
    return build_diff_excerpt(patches, {*base, *head}, tuple(base.values()), max_chars)


def _is_authored_by(item: _Authored, user_id: int) -> bool:
    return item.user is not None and item.user.id == user_id


class GitHubForge:
    name: Literal["github"] = "github"

    def __init__(self, egress: EgressClient, token: str, api_base: str = API_BASE) -> None:
        self._egress = egress
        self._headers = HEADERS | {"Authorization": f"Bearer {token}"}
        self._api_base = api_base.rstrip("/")
        self._trees: dict[tuple[str, str], Tree] = {}
        self._agent: int | None = None
        self._agent_lock = asyncio.Lock()

    # HTTP

    async def _send(self, method: str, path: str, **kw: Any) -> Any:
        url = self._api_base + path
        try:
            response = await self._egress.request(method, url, headers=self._headers, **kw)
        except ContextProofError:
            raise
        except Exception as err:  # noqa: BLE001 -- only security/egress.py may import httpx
            # `from None`: a protocol error's message can quote the Authorization header.
            reason = type(err).__name__
            raise ForgeRetryableError(f"GitHub {method} failed: {reason}") from None
        if not response.is_success:
            raise _error(method, response)
        return response

    async def _call[T](self, shape: type[T], method: str, path: str, **kw: Any) -> T:
        response = await self._send(method, path, **kw)
        try:
            return _adapter(shape).validate_json(response.content)
        except ValidationError:  # its message would quote the response
            message = f"GitHub {method} returned a malformed response"
            raise ForgePermanentError(message, status=response.status_code) from None

    async def _pages[T](
        self, shape: type[T], path: str, params: Mapping[str, str] | None = None
    ) -> AsyncIterator[T]:
        """Items of a listing, up to the page limit (T14)."""
        for page in range(1, MAX_PAGES + 1):
            query = {**(params or {}), "per_page": PAGE_SIZE, "page": page}
            items = await self._call(list[shape], "GET", path, params=query)
            for item in items:
                yield item
            if len(items) < PAGE_SIZE:
                return
        logger.warning("GitHub listing cut at the page limit: %s", shape.__name__.strip("_"))

    async def _agent_id(self) -> int:
        """The token's own user id, read once per process on first use."""
        async with self._agent_lock:
            if self._agent is None:
                self._agent = (await self._call(_User, "GET", "/user")).id
        return self._agent

    # Git objects

    async def _tree(self, repo: RepoRef, ref: str) -> Tree:
        key = (repo.full_name, ref)
        if cached := self._trees.get(key):
            return cached
        path = f"{_root(repo)}/git/trees/{_quoted(ref)}"
        listing = await self._call(_TreeListing, "GET", path, params={"recursive": "1"})
        if listing.truncated:  # an instruction file could be missing without anyone knowing
            raise ForgePermanentError("GitHub truncated the tree listing")
        tree = _parse_tree(listing.tree)
        if SHA.fullmatch(ref):  # only a commit sha always names the same tree
            if len(self._trees) >= CACHED_TREES:
                del self._trees[next(iter(self._trees))]
            self._trees[key] = tree
        return tree

    async def _content(self, repo: RepoRef, ref: str, path: str, blob: Blob) -> bytes:
        url = f"{_root(repo)}/contents/{_quoted(path)}"
        found = await self._call(_Content, "GET", url, params={"ref": ref})
        # GitHub follows symlinks here, so the answer must be the blob the tree lists.
        if (found.path, found.sha) != (path, blob.oid):
            raise ForgePermanentError("GitHub returned other content than the tree lists")
        try:
            return base64.b64decode(found.content.replace("\n", ""), validate=True)
        except ValueError:
            raise ForgePermanentError("GitHub returned malformed base64") from None

    async def _texts(
        self, repo: RepoRef, version: _Version, paths: Iterable[str], found: _Found
    ) -> dict[str, str]:
        """Contents of the paths present at `version`; those over the limit go to `oversized`."""
        texts = {}
        # ponytail: one request per distinct instruction file, in sequence; cap the total if
        # repositories with hundreds of them appear.
        for path in sorted(set(paths) & version.tree.files.keys()):
            blob = version.tree.files[path]
            if blob.size > MAX_BLOB_BYTES:
                found.oversized.add(path)
                continue
            if blob.oid not in found.texts:
                content = await self._content(repo, version.sha, path, blob)
                found.texts[blob.oid] = content.decode(errors="replace")
            texts[path] = found.texts[blob.oid]
        return texts

    # Reads

    async def _versions(self, trigger: Trigger) -> tuple[_Version, _Version, _Version]:
        """The merge base, the head and the default branch tip."""
        repo = trigger.repo
        compare = f"{_root(repo)}/compare/{trigger.base_sha}...{trigger.head_sha}"
        merge_base = (await self._call(_MergeBase, "GET", compare)).merge_base_commit.sha
        tip = await self.get_ref_sha(repo, trigger.default_branch)
        if tip is None:
            raise ForgeNotFound("the default branch was not found", status=404)
        shas = (merge_base, trigger.head_sha, tip)
        old, new, default = [_Version(sha, await self._tree(repo, sha)) for sha in shas]
        return old, new, default

    async def _instructions(self, repo: RepoRef, versions: Sequence[_Version]) -> dict[str, Any]:
        """The instruction, policy and oversized fields of a snapshot."""
        old, new, default = versions
        found = _Found(set(), {})
        base_files, head_files = [
            await self._texts(repo, v, filter(_is_instruction_path, v.tree.files), found)
            for v in (old, new)
        ]
        policy = (await self._texts(repo, default, [POLICY_PATH], found)).get(POLICY_PATH)
        targets = [rule.file for rule in load_policy(policy).rules]
        return {
            "instruction_files_base": base_files,
            "instruction_files_head": head_files,
            "policy_file": policy,
            "policy_target_files": await self._texts(repo, default, targets, found),
            "oversized_files": tuple(sorted(found.oversized)),
        }

    async def snapshot(self, trigger: Trigger, *, max_diff_chars: int) -> Snapshot:
        repo = trigger.repo
        pull_path = f"{_root(repo)}/pulls/{trigger.pr_number}"
        pull = await self._call(_PullDetail, "GET", pull_path)
        versions = await self._versions(trigger)
        old, new, default = versions
        files = [item async for item in self._pages(_File, f"{pull_path}/files")]
        fields = await self._instructions(repo, versions)
        too_large = pull.changed_files > MAX_CHANGED_FILES
        excerpt, truncated = "", True
        if not too_large:
            patches = [_patch(item, old.tree, new.tree) for item in files]
            excerpt, truncated = _excerpt(patches, fields, max_diff_chars)
        return Snapshot(
            trigger=trigger, merge_base_sha=old.sha, default_branch_sha=default.sha,
            changed_files=tuple(map(_change, files)), changeset_too_large=too_large,
            diff_excerpt=excerpt, diff_truncated=truncated or len(files) < pull.changed_files,
            skipped_non_regular=len(set().union(*(v.tree.dropped for v in versions))),
            **fields,
        )  # fmt: skip

    async def read_file(self, repo: RepoRef, path: str, ref: str) -> str | None:
        blob = (await self._tree(repo, ref)).files.get(path)
        if blob is None or blob.size > MAX_BLOB_BYTES:
            return None
        try:
            return (await self._content(repo, ref, path, blob)).decode(errors="replace")
        except ForgeNotFound:
            return None

    async def list_tree(self, repo: RepoRef, ref: str) -> tuple[str, ...]:
        return tuple(sorted((await self._tree(repo, ref)).files))

    async def get_pr_head_sha(self, repo: RepoRef, pr_number: int) -> str:
        return (await self._call(_Pull, "GET", f"{_root(repo)}/pulls/{pr_number}")).head.sha

    async def get_ref_sha(self, repo: RepoRef, branch: str) -> str | None:
        path = f"{_root(repo)}/git/ref/heads/{_quoted(ensure_safe_ref(branch))}"
        try:
            found = await self._call(_Ref, "GET", path)
        except ForgeNotFound:
            return None
        if found.ref != f"refs/heads/{branch}":
            raise ForgePermanentError("GitHub returned another ref")
        return found.object.sha

    async def get_commit(self, repo: RepoRef, sha: str) -> tuple[tuple[str, ...], str]:
        path = f"{_root(repo)}/git/commits/{_full(sha)}"
        commit = await self._call(_Commit, "GET", path)
        return tuple(parent.sha for parent in commit.parents), commit.tree.sha

    async def compare_paths(
        self, repo: RepoRef, base_sha: str, head_sha: str
    ) -> tuple[tuple[ChangedFile, ...], bool]:
        path = f"{_root(repo)}/compare/{_full(base_sha)}...{_full(head_sha)}"
        files = (await self._call(_Comparison, "GET", path)).files
        changes = tuple(chain.from_iterable(map(_without_rename, files)))
        # A full list cannot be told from a cut one, so it counts as truncated.
        return changes, len(files) >= COMPARE_FILE_LIMIT

    async def _agent_pulls(
        self, repo: RepoRef, params: Mapping[str, str] | None = None
    ) -> AsyncIterator[_ListedPull]:
        """Open pull requests the agent opened from a branch of `repo` itself, never a fork's."""
        # Anyone may open a pull request from a repair branch, so the author is checked too.
        agent = await self._agent_id()
        query = {"state": "open", **(params or {})}
        async for pull in self._pages(_ListedPull, f"{_root(repo)}/pulls", query):
            source = pull.head.repo
            is_local = source and source.full_name.casefold() == repo.full_name.casefold()
            if is_local and _is_authored_by(pull, agent):
                yield pull

    async def find_open_pr_by_head(
        self, repo: RepoRef, head_branch: str, *, base: str | None = None
    ) -> str | None:
        """`base`, when given, is the planned base branch the pull request must target."""
        # GitHub ignores a head filter it cannot parse, so each result is checked again.
        head = {"head": f"{repo.owner}:{head_branch}"}
        async for pull in self._agent_pulls(repo, head):
            if pull.head.ref == head_branch and base in (None, pull.base.ref):
                return pull.html_url
        return None

    async def find_open_prs_by_head_prefix(self, repo: RepoRef, prefix: str) -> tuple[str, ...]:
        return tuple(
            [
                pull.html_url
                async for pull in self._agent_pulls(repo)
                if pull.head.ref.startswith(prefix) and BRANCH_PATTERN.fullmatch(pull.head.ref)
            ]
        )

    async def find_comment_by_marker(
        self, repo: RepoRef, pr_number: int, marker: str
    ) -> tuple[str, str] | None:
        # Anyone can post the marker, so only the agent's own report counts.
        agent = await self._agent_id()
        path = f"{_root(repo)}/issues/{pr_number}/comments"
        async for comment in self._pages(_Comment, path):  # oldest first
            # The report opens with its marker; a body that only quotes it is something else.
            body = comment.body or ""
            if _is_authored_by(comment, agent) and body.startswith(marker):
                return str(comment.id), body
        return None

    async def get_status(self, repo: RepoRef, sha: str, context: str) -> tuple[str, str] | None:
        path = f"{_root(repo)}/commits/{_full(sha)}/statuses"
        async for status in self._pages(_Status, path):  # newest first
            if status.context == context:
                return status.state, status.description or ""
        return None

    # Writes: ONLY called by ActionGateway.

    async def _create(self, path: str, payload: Mapping[str, object]) -> str:
        return (await self._call(_Object, "POST", path, json=payload)).sha

    async def _writable(
        self, repo: RepoRef, base_sha: str, paths: Collection[str]
    ) -> dict[str, Blob]:
        """The base tree's files, once every path is known to be safe to rewrite."""
        files = (await self._tree(repo, base_sha)).files
        if outside := sorted(set(paths) - files.keys()):
            raise PolicyViolation("only existing regular files can be written", paths=outside)
        for path in paths:
            if files[path].size > MAX_BLOB_BYTES:
                raise PolicyViolation("file is too large to rewrite", paths=[path])
            content = await self._content(repo, base_sha, path, files[path])
            try:  # reads decode with replacement, so another encoding would be corrupted
                content.decode()
            except UnicodeDecodeError as err:
                raise PolicyViolation("file is not UTF-8", paths=[path]) from err
        return files

    async def create_repair_branch(
        self, repo: RepoRef, branch: str, base_sha: str, files: dict[str, str], message: str
    ) -> str:
        """Blobs, tree and commit first; the ref last, so the branch appears only complete."""
        if not WRITABLE_BRANCH.fullmatch(branch) or ".." in branch:
            raise PolicyViolation("only contextproof/* branches can be written", ref=branch)
        if not SHA.fullmatch(base_sha):
            raise PolicyViolation("base must be a full commit sha", ref=base_sha)
        git = f"{_root(repo)}/git"
        _parents, base_tree = await self.get_commit(repo, base_sha)
        current = await self._writable(repo, base_sha, files)
        entries = []
        for path, text in files.items():
            content = base64.b64encode(text.encode()).decode()
            blob = await self._create(f"{git}/blobs", {"content": content, "encoding": "base64"})
            entries.append({"path": path, "mode": current[path].mode, "type": "blob", "sha": blob})
        tree = await self._create(f"{git}/trees", {"base_tree": base_tree, "tree": entries})
        payload = {"message": message, "tree": tree, "parents": [base_sha]}
        commit = await self._create(f"{git}/commits", payload)
        # Creating a ref fails if it exists: nothing is ever overwritten.
        await self._send("POST", f"{git}/refs", json={"ref": f"refs/heads/{branch}", "sha": commit})
        return commit

    async def open_pull_request(
        self, repo: RepoRef, head: str, base: str, title: str, body: str
    ) -> str:
        payload = {"head": head, "base": base, "title": title, "body": body}
        return (await self._call(_Link, "POST", f"{_root(repo)}/pulls", json=payload)).html_url

    async def upsert_comment(self, repo: RepoRef, pr_number: int, marker: str, body: str) -> str:
        issues = f"{_root(repo)}/issues"
        if found := await self.find_comment_by_marker(repo, pr_number, marker):
            method, path = "PATCH", f"{issues}/comments/{found[0]}"
        else:
            method, path = "POST", f"{issues}/{pr_number}/comments"
        return str((await self._call(_Id, method, path, json={"body": body})).id)

    async def set_status(
        self,
        repo: RepoRef,
        sha: str,
        context: str,
        state: Literal["success", "failure", "pending", "error"],
        description: str,
    ) -> None:
        short = description[:MAX_DESCRIPTION_CHARS]
        payload = {"state": state, "context": context, "description": short}
        await self._send("POST", f"{_root(repo)}/statuses/{_full(sha)}", json=payload)
