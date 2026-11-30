"""ForgePort (API_CONTRACTS section 2.1). Frozen after S0.

Write methods are called only by actions/gateway.py.
"""

from typing import Literal, Protocol

from contextproof_agent.domain.models import ChangedFile, RepoRef, Snapshot, Trigger


class ForgePort(Protocol):
    name: Literal["github", "local"]

    # Reads: no gateway needed; results are untrusted content.
    async def snapshot(self, trigger: Trigger, *, max_diff_chars: int) -> Snapshot: ...

    async def read_file(self, repo: RepoRef, path: str, ref: str) -> str | None: ...

    async def list_tree(self, repo: RepoRef, ref: str) -> tuple[str, ...]: ...

    async def get_pr_head_sha(self, repo: RepoRef, pr_number: int) -> str: ...

    async def get_ref_sha(self, repo: RepoRef, branch: str) -> str | None: ...

    async def get_commit(self, repo: RepoRef, sha: str) -> tuple[tuple[str, ...], str]: ...

    async def compare_paths(
        self, repo: RepoRef, base_sha: str, head_sha: str
    ) -> tuple[tuple[ChangedFile, ...], bool]:
        """Paths changed between two commits, without rename detection, and `truncated`."""
        ...

    async def find_open_pr_by_head(self, repo: RepoRef, head_branch: str, base: str) -> str | None:
        """URL of the agent's own open pull request from `head_branch` into `base`."""
        ...

    async def find_open_prs_by_head_prefix(self, repo: RepoRef, prefix: str) -> tuple[str, ...]: ...

    async def find_comment_by_marker(
        self, repo: RepoRef, pr_number: int, marker: str
    ) -> tuple[str, str] | None: ...

    async def get_status(self, repo: RepoRef, sha: str, context: str) -> tuple[str, str] | None: ...

    # Writes: ONLY called by ActionGateway.
    async def create_repair_branch(
        self, repo: RepoRef, branch: str, base_sha: str, files: dict[str, str], message: str
    ) -> str: ...

    async def open_pull_request(
        self, repo: RepoRef, head: str, base: str, title: str, body: str
    ) -> str: ...

    async def upsert_comment(
        self, repo: RepoRef, pr_number: int, marker: str, body: str
    ) -> str: ...

    async def set_status(
        self,
        repo: RepoRef,
        sha: str,
        context: str,
        state: Literal["success", "failure", "pending", "error"],
        description: str,
    ) -> None: ...
