"""In-memory ForgePort: scripted reads, recorded writes, gates around every write."""

import asyncio
import hashlib
import re
from typing import Literal

from contextproof_agent.domain.errors import ForgePermanentError
from contextproof_agent.domain.models import ChangedFile, RepoRef, Snapshot, Trigger
from tests.helpers.builders import INSTRUCTIONS

CONFLICT = 422
REPAIR_HEAD = re.compile(r"contextproof/repair/pr-[0-9]{1,8}-[0-9a-f]{7}")


def _scenario_tree(snapshot: Snapshot) -> dict[tuple[str, str], str]:
    """The files `make_snapshot` describes: the documented script moves in this PR."""
    base, head = snapshot.merge_base_sha, snapshot.trigger.head_sha
    return {
        (base, "AGENTS.md"): INSTRUCTIONS,
        (base, "scripts/test.sh"): "",
        (head, "AGENTS.md"): INSTRUCTIONS,
        (head, "tools/test.sh"): "",
    }


class FakeForge:
    """`before_send[method]` blocks before the write is applied.

    `after_send[method]` applies the write and then blocks, for "sent but not answered".
    """

    name: Literal["local"] = "local"

    def __init__(
        self,
        snapshot: Snapshot,
        *,
        files: dict[tuple[str, str], str] | None = None,
        pr_head: str | None = None,
    ) -> None:
        self._snapshot = snapshot
        self.files = _scenario_tree(snapshot) if files is None else files
        self.pr_head = pr_head or snapshot.trigger.head_sha
        self.writes: list[tuple[str, dict]] = []
        self.before_send: dict[str, asyncio.Event] = {}
        self.after_send: dict[str, asyncio.Event] = {}
        self.refs: dict[str, str] = {}
        self.commits: dict[str, tuple[tuple[str, ...], str]] = {}
        self.prs: dict[str, str] = {}
        self.pr_head_repos: dict[str, str] = {}  # head -> repo, when not the target repo
        self.pr_bases: dict[str, str] = {}  # head -> base branch of the pull request
        self.comments: dict[tuple[int, str], tuple[str, str]] = {}
        self.statuses: dict[tuple[str, str], tuple[str, str]] = {}
        self.written: dict[str, tuple[str, ...]] = {}  # commit sha -> paths it wrote
        self.comparisons: dict[tuple[str, str], tuple[tuple[ChangedFile, ...], bool]] = {}

    async def snapshot(self, trigger: Trigger, *, max_diff_chars: int) -> Snapshot:
        return self._snapshot.model_copy(update={"trigger": trigger})

    async def read_file(self, repo: RepoRef, path: str, ref: str) -> str | None:
        return self.files.get((ref, path))

    async def list_tree(self, repo: RepoRef, ref: str) -> tuple[str, ...]:
        return tuple(sorted(path for file_ref, path in self.files if file_ref == ref))

    async def get_pr_head_sha(self, repo: RepoRef, pr_number: int) -> str:
        return self.pr_head

    async def get_ref_sha(self, repo: RepoRef, branch: str) -> str | None:
        return self.refs.get(branch)

    async def get_commit(self, repo: RepoRef, sha: str) -> tuple[tuple[str, ...], str]:
        return self.commits[sha]

    async def compare_paths(
        self, repo: RepoRef, base_sha: str, head_sha: str
    ) -> tuple[tuple[ChangedFile, ...], bool]:
        if scripted := self.comparisons.get((base_sha, head_sha)):
            return scripted
        paths = sorted(self.written.get(head_sha, ()))
        changes = (ChangedFile(path=p, status="modified", previous_path=None) for p in paths)
        return tuple(changes), False

    async def find_open_pr_by_head(self, repo: RepoRef, head_branch: str, base: str) -> str | None:
        return self.prs.get(head_branch) if self.pr_bases.get(head_branch) == base else None

    async def find_open_prs_by_head_prefix(self, repo: RepoRef, prefix: str) -> tuple[str, ...]:
        return tuple(
            url
            for head, url in self.prs.items()
            if head.startswith(prefix)
            and REPAIR_HEAD.fullmatch(head)
            and self.pr_head_repos.get(head, repo.full_name) == repo.full_name
        )

    async def find_comment_by_marker(
        self, repo: RepoRef, pr_number: int, marker: str
    ) -> tuple[str, str] | None:
        return self.comments.get((pr_number, marker))

    async def get_status(self, repo: RepoRef, sha: str, context: str) -> tuple[str, str] | None:
        return self.statuses.get((sha, context))

    async def _send(self, method: str, args: dict, apply) -> None:
        if gate := self.before_send.get(method):
            await gate.wait()
        self.writes.append((method, args))
        apply()
        if gate := self.after_send.get(method):
            await gate.wait()

    async def create_repair_branch(
        self, repo: RepoRef, branch: str, base_sha: str, files: dict[str, str], message: str
    ) -> str:
        sha = hashlib.sha1(f"{branch}{base_sha}{sorted(files.items())}".encode()).hexdigest()

        def apply() -> None:
            if branch in self.refs:
                raise ForgePermanentError("branch exists", status=CONFLICT)
            self.refs[branch] = sha
            self.commits[sha] = ((base_sha,), f"tree-{sha}")
            self.written[sha] = tuple(files)
            self.files.update({(sha, path): content for path, content in files.items()})

        args = {"branch": branch, "base_sha": base_sha, "files": files, "message": message}
        await self._send("create_repair_branch", args, apply)
        return sha

    async def open_pull_request(
        self, repo: RepoRef, head: str, base: str, title: str, body: str
    ) -> str:
        url = f"local://{repo.full_name}/pull/{100 + len(self.prs)}"
        args = {"head": head, "base": base, "title": title, "body": body}

        def apply() -> None:
            self.prs[head] = url
            self.pr_bases[head] = base

        await self._send("open_pull_request", args, apply)
        return url

    async def upsert_comment(self, repo: RepoRef, pr_number: int, marker: str, body: str) -> str:
        comment_id = "comment-1"
        key = (pr_number, marker)
        args = {"pr_number": pr_number, "marker": marker, "body": body}
        await self._send(
            "upsert_comment", args, lambda: self.comments.update({key: (comment_id, body)})
        )
        return comment_id

    async def set_status(
        self, repo: RepoRef, sha: str, context: str, state: str, description: str
    ) -> None:
        args = {"sha": sha, "context": context, "state": state, "description": description}
        await self._send(
            "set_status",
            args,
            lambda: self.statuses.update({(sha, context): (state, description)}),
        )
