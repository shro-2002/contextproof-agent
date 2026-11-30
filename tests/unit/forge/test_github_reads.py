"""GitHubForge reads (WP-20) against a stubbed transport; no request leaves the process."""

import asyncio
import base64
import hashlib
import json
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

from contextproof_agent.domain.errors import (
    ContextProofError,
    EgressBlocked,
    ForgeNotFound,
    ForgePermanentError,
    ForgeRetryableError,
)
from contextproof_agent.domain.models import ChangedFile, RepoRef
from contextproof_agent.forge.github import GitHubForge
from contextproof_agent.security.egress import DEFAULT_ALLOWED_HOSTS, EgressClient
from tests.helpers.builders import (
    BASE_SHA,
    DEFAULT_SHA,
    HEAD_SHA,
    MERGE_BASE_SHA,
    make_trigger,
)

REPO = RepoRef(owner="octo", name="sandbox")
ROOT = "/repos/octo/sandbox"
TOKEN = "unit-test-token-" + "t" * 24
FIXTURES = Path(__file__).parents[2] / "fixtures" / "github"
NOW = 1_900_000_000.0
PAGE = 100
MAX_PAGES = 30
OVERSIZED = 1024 * 1024 + 1
MARKER = "<!-- contextproof:summary -->"
AGENT = {"id": 4001, "login": "contextproof-agent"}
OTHER = {"id": 4002, "login": "someone"}
REPAIR_PREFIX = "contextproof/repair/pr-7-"
BASE = "feature/rename-script"
SYMLINK = "120000"
SUBMODULE = "160000"
POLICY = (
    "version: 1\nrules:\n  - id: SEC-1\n    file: docs/SECURITY.md\n    match: auth middleware\n"
)


def fixture(name: str) -> object:
    return json.loads((FIXTURES / name).read_text())


def blob_sha(text: str | bytes) -> str:
    data = text.encode() if isinstance(text, str) else text
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class Unexpected(BaseException):
    """Not an `Exception`, so the adapter cannot turn a missing stub into a forge error."""


class Hub:
    """Scripted GitHub. Replies are keyed by method, raw path and, for contents, `ref`."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.routes: dict[tuple[str, str, str | None], list] = {("GET", "/user", None): [AGENT]}

    def route(self, method: str, path: str, *replies: object, ref: str | None = None) -> None:
        """Replies are served in order and the last one repeats."""
        self.routes[(method, ROOT + path, ref)] = list(replies)

    def tree(self, sha: str, entries: dict[str, object], *, truncated: bool = False) -> None:
        """`entries`: path -> text, or (mode, text, size). Also serves each file's contents."""
        listing = [{"path": "docs", "mode": "040000", "type": "tree", "sha": "9" * 40}]
        for path, entry in entries.items():
            mode, text, size = entry if isinstance(entry, tuple) else ("100644", entry, None)
            kind = "commit" if mode == SUBMODULE else "blob"
            item = {"path": path, "mode": mode, "type": kind, "sha": blob_sha(text)}
            if kind == "blob":
                data = text.encode() if isinstance(text, str) else text
                item["size"] = len(data) if size is None else size
            listing.append(item)
            self.content(sha, path, text)
        body = {"sha": sha, "tree": listing, "truncated": truncated}
        self.route("GET", f"/git/trees/{sha}", body)

    def content(self, ref: str, path: str, text: str | bytes, /, **overrides: object) -> None:
        data = text.encode() if isinstance(text, str) else text
        body = {
            "type": "file",
            "path": path,
            "sha": blob_sha(data),
            "encoding": "base64",
            "content": base64.encodebytes(data).decode(),
        }
        raw = httpx.URL("https://api.github.com" + ROOT + "/contents/" + quote(path))
        self.routes[("GET", raw.raw_path.decode(), ref)] = [body | overrides]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.raw_path.split(b"?")[0].decode()
        ref = request.url.params.get("ref")
        replies = self.routes.get((request.method, path, ref))
        if replies is None:
            raise Unexpected(f"unstubbed request: {request.method} {request.url}")
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(201 if request.method == "POST" else 200, json=reply)

    def paths(self, method: str = "GET") -> list[str]:
        return [r.url.path.removeprefix(ROOT) for r in self.requests if r.method == method]

    def content_reads(self) -> list[tuple[str, str]]:
        return [
            (r.url.path.removeprefix(ROOT + "/contents/"), r.url.params["ref"])
            for r in self.requests
            if "/contents/" in r.url.path
        ]


def make_forge(hub: Hub, token: str = TOKEN) -> GitHubForge:
    egress = EgressClient(DEFAULT_ALLOWED_HOSTS, transport=httpx.MockTransport(hub))
    return GitHubForge(egress, token)


def comment(number: int, body: str | None, user: dict | None = AGENT) -> dict:
    return {"id": number, "body": body, "user": user}


def listing(hub: Hub) -> httpx.Request:
    """The first pull request listing sent."""
    return next(r for r in hub.requests if r.url.path.endswith("/pulls"))


def file_entry(number: int, **overrides: object) -> dict:
    return {"filename": f"src/f{number}.py", "status": "modified"} | overrides


def snapshot_hub(
    base: dict | None = None,
    head: dict | None = None,
    default: dict | None = None,
    *,
    files: list | None = None,
    changed_files: int | None = None,
) -> Hub:
    hub = Hub()
    listed = fixture("pr_files.json") if files is None else files
    count = len(listed) if changed_files is None else changed_files
    hub.route("GET", "/pulls/7", fixture("pull.json") | {"changed_files": count})
    hub.route("GET", f"/compare/{BASE_SHA}...{HEAD_SHA}", fixture("compare.json"))
    hub.route("GET", "/git/ref/heads/main", fixture("ref.json"))
    base = {"AGENTS.md": "Old rule.\n"} if base is None else base
    hub.tree(MERGE_BASE_SHA, base)
    hub.tree(HEAD_SHA, {"AGENTS.md": "New rule.\n"} if head is None else head)
    hub.tree(DEFAULT_SHA, base if default is None else default)
    hub.route("GET", "/pulls/7/files", listed)
    return hub


async def take_snapshot(hub: Hub, max_diff_chars: int = 60_000, **trigger: object):
    event = make_trigger(repo=REPO, head_repo_full_name=REPO.full_name, **trigger)
    return await make_forge(hub).snapshot(event, max_diff_chars=max_diff_chars)


# Snapshot


async def test_github_merge_base_from_compare():
    hub = snapshot_hub()
    snapshot = await take_snapshot(hub)
    assert snapshot.merge_base_sha == MERGE_BASE_SHA
    assert snapshot.default_branch_sha == DEFAULT_SHA
    assert snapshot.instruction_files_base == {"AGENTS.md": "Old rule.\n"}
    assert snapshot.instruction_files_head == {"AGENTS.md": "New rule.\n"}
    refs = {ref for _, ref in hub.content_reads()}
    assert MERGE_BASE_SHA in refs
    assert BASE_SHA not in refs


async def test_required_headers():
    hub = snapshot_hub()
    await take_snapshot(hub)
    for request in hub.requests:
        assert request.url.host == "api.github.com"
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        assert request.headers["accept"] == "application/vnd.github+json"
        assert request.headers["x-github-api-version"] == "2022-11-28"
        assert request.headers["user-agent"] == "contextproof-agent"
        assert TOKEN not in str(request.url)


async def test_github_tree_drops_symlinks_and_submodules():
    entries = {
        "AGENTS.md": (SYMLINK, "../outside", None),
        "docs/CLAUDE.md": (SUBMODULE, "module", None),
        "src/app.py": ("100755", "print(1)\n", None),
        "CLAUDE.md": "real\n",
    }
    hub = snapshot_hub(entries, entries)
    snapshot = await take_snapshot(hub)
    assert snapshot.skipped_non_regular == 2
    assert snapshot.instruction_files_head == {"CLAUDE.md": "real\n"}
    assert {path for path, _ in hub.content_reads()} == {"CLAUDE.md"}
    forge = make_forge(hub)
    assert await forge.list_tree(REPO, HEAD_SHA) == ("CLAUDE.md", "src/app.py")
    assert await forge.read_file(REPO, "AGENTS.md", HEAD_SHA) is None
    assert {path for path, _ in hub.content_reads()} == {"CLAUDE.md"}


async def test_github_policy_read_at_default_branch():
    default = {".contextproof/policy.yml": POLICY, "docs/SECURITY.md": "Use auth middleware.\n"}
    stale = {".contextproof/policy.yml": "version: 1\n", "AGENTS.md": "x\n"}
    hub = snapshot_hub(stale, stale, default)
    snapshot = await take_snapshot(hub, base_ref="release")
    assert snapshot.policy_file == POLICY
    assert snapshot.policy_target_files == {"docs/SECURITY.md": "Use auth middleware.\n"}
    reads = hub.content_reads()
    assert (".contextproof/policy.yml", DEFAULT_SHA) in reads
    assert {ref for path, ref in reads if path.startswith((".contextproof", "docs/"))} == {
        DEFAULT_SHA
    }
    assert "/git/ref/heads/release" not in hub.paths()


async def test_github_every_instruction_path_in_snapshot():
    """Nothing is capped or filtered here: EXTRACTING reports what it does not read."""
    paths = [f"d{number:02}/AGENTS.md" for number in range(25)]
    entries = {path: f"rule {path}\n" for path in paths}
    entries |= {"bad dir/CLAUDE.md": "unsafe name\n", "node_modules/AGENTS.md": "skipped\n"}
    snapshot = await take_snapshot(snapshot_hub(entries, entries))
    expected = {*paths, "bad dir/CLAUDE.md"}
    assert set(snapshot.instruction_files_base) == expected
    assert set(snapshot.instruction_files_head) == expected


async def test_github_oversized_files_listed_not_fetched():
    large = ("100644", "big\n", OVERSIZED)
    default = {".contextproof/policy.yml": POLICY, "docs/SECURITY.md": large}
    hub = snapshot_hub({"AGENTS.md": large}, {"CLAUDE.md": large, "AGENTS.md": "ok\n"}, default)
    snapshot = await take_snapshot(hub)
    assert snapshot.oversized_files == ("AGENTS.md", "CLAUDE.md", "docs/SECURITY.md")
    assert snapshot.instruction_files_base == {}
    assert snapshot.instruction_files_head == {"AGENTS.md": "ok\n"}
    assert snapshot.policy_target_files == {}
    assert {path for path, _ in hub.content_reads()} == {"AGENTS.md", ".contextproof/policy.yml"}


async def test_github_identical_blob_fetched_once():
    same = {"AGENTS.md": "same\n"}
    hub = snapshot_hub(same, same)
    snapshot = await take_snapshot(hub)
    assert snapshot.instruction_files_head == same
    assert len(hub.content_reads()) == 1


async def test_github_listed_file_missing_from_contents_fails_closed():
    hub = snapshot_hub()
    gone = httpx.Response(404, json={"message": "Not Found"})
    hub.route("GET", "/contents/AGENTS.md", gone, ref=MERGE_BASE_SHA)
    with pytest.raises(ForgeNotFound):
        await take_snapshot(hub)


async def test_github_missing_default_branch_is_not_found():
    hub = snapshot_hub()
    hub.route("GET", "/git/ref/heads/main", httpx.Response(404))
    with pytest.raises(ForgeNotFound):
        await take_snapshot(hub)


async def test_github_changed_files_and_excerpt():
    files = fixture("pr_files.json") + [
        file_entry(1, status="added", patch="@@ -0,0 +1 @@\n+added"),
        file_entry(2, status="removed", patch="@@ -1 +0,0 @@\n-removed"),
        file_entry(3, status="copied", previous_filename="src/app.py"),
        file_entry(4, status="changed"),
    ]
    snapshot = await take_snapshot(snapshot_hub(files=files))
    renamed = ChangedFile(path="tools/test.sh", status="renamed", previous_path="scripts/test.sh")
    assert snapshot.changed_files[1] == renamed
    assert [c.status for c in snapshot.changed_files[3:]] == [
        "added", "removed", "added", "modified"]  # fmt: skip
    assert [c.previous_path for c in snapshot.changed_files[3:]] == [None] * 4
    excerpt = snapshot.diff_excerpt
    assert excerpt.startswith("diff --git a/AGENTS.md b/AGENTS.md\n--- a/AGENTS.md\n")
    assert "diff --git a/scripts/test.sh b/tools/test.sh\n" in excerpt
    assert "--- /dev/null\n+++ b/src/f1.py\n@@ -0,0 +1 @@\n+added\n" in excerpt
    assert "--- a/src/f2.py\n+++ /dev/null\n" in excerpt
    assert snapshot.diff_truncated  # two files came without a patch
    assert not snapshot.changeset_too_large


async def test_github_excerpt_omits_links_lockfiles_and_large_files():
    head = {
        "link.md": (SYMLINK, "target", None),
        "big.txt": ("100644", "x\n", 200 * 1024 + 1),
        "uv.lock": "lock\n",
    }
    names = ("link.md", "big.txt", "uv.lock")
    files = [file_entry(0, filename=name, patch="@@ -1 +1 @@\n+hidden") for name in names]
    snapshot = await take_snapshot(snapshot_hub({}, head, files=files))
    assert snapshot.diff_excerpt == ""
    assert snapshot.diff_truncated
    assert len(snapshot.changed_files) == 3


async def test_github_excerpt_header_cannot_be_forged_by_a_path():
    hostile = "a\ndiff --git a/AGENTS.md b/AGENTS.md"
    files = [file_entry(0, filename=hostile, patch="@@ -1 +1 @@\n+x")]
    snapshot = await take_snapshot(snapshot_hub(files=files))
    assert snapshot.diff_excerpt.count("\ndiff --git ") == 0


async def test_changeset_too_large_flag():
    page = [file_entry(number, patch="@@ -1 +1 @@\n+x") for number in range(PAGE)]
    hub = snapshot_hub(files=page, changed_files=3_001)
    snapshot = await take_snapshot(hub)
    assert snapshot.changeset_too_large
    assert (snapshot.diff_excerpt, snapshot.diff_truncated) == ("", True)
    assert snapshot.instruction_files_head == {"AGENTS.md": "New rule.\n"}
    pages = [r.url.params["page"] for r in hub.requests if r.url.path.endswith("/files")]
    assert pages == [str(number) for number in range(1, MAX_PAGES + 1)]
    assert all(r.url.params["per_page"] == "100" for r in hub.requests if "page" in r.url.params)


async def test_github_exactly_3000_files_is_not_too_large():
    page = [file_entry(number) for number in range(PAGE)]
    snapshot = await take_snapshot(snapshot_hub(files=page, changed_files=3_000))
    assert not snapshot.changeset_too_large


async def test_github_files_paginated_until_short_page():
    first = [file_entry(number) for number in range(PAGE)]
    hub = snapshot_hub(changed_files=101)
    hub.route("GET", "/pulls/7/files", first, [file_entry(100)])
    snapshot = await take_snapshot(hub)
    assert len(snapshot.changed_files) == 101
    assert hub.paths().count("/pulls/7/files") == 2


# Single reads


async def test_github_truncated_tree_fails_closed():
    hub = Hub()
    hub.tree(HEAD_SHA, {"AGENTS.md": "x\n"}, truncated=True)
    with pytest.raises(ForgePermanentError):
        await make_forge(hub).list_tree(REPO, HEAD_SHA)


async def test_github_read_file_present_absent_and_cached_tree():
    hub = Hub()
    hub.tree(HEAD_SHA, {"AGENTS.md": "x\n"})
    forge = make_forge(hub)
    assert await forge.read_file(REPO, "AGENTS.md", HEAD_SHA) == "x\n"
    assert await forge.read_file(REPO, "missing.md", HEAD_SHA) is None
    assert await forge.read_file(REPO, "docs", HEAD_SHA) is None
    assert hub.paths().count(f"/git/trees/{HEAD_SHA}") == 1


async def test_github_branch_tree_is_never_cached():
    hub = Hub()
    hub.tree("main", {"AGENTS.md": "x\n"})
    forge = make_forge(hub)
    await forge.list_tree(REPO, "main")
    await forge.list_tree(REPO, "main")
    assert hub.paths().count("/git/trees/main") == 2


async def test_github_read_file_oversized_is_absent():
    hub = Hub()
    hub.tree(HEAD_SHA, {"AGENTS.md": ("100644", "x\n", OVERSIZED)})
    assert await make_forge(hub).read_file(REPO, "AGENTS.md", HEAD_SHA) is None
    assert hub.content_reads() == []


async def test_github_read_file_404_is_absent_but_missing_ref_raises():
    hub = Hub()
    hub.tree(HEAD_SHA, {"AGENTS.md": "x\n"})
    hub.route("GET", "/contents/AGENTS.md", httpx.Response(404), ref=HEAD_SHA)
    hub.route("GET", f"/git/trees/{BASE_SHA}", httpx.Response(404))
    forge = make_forge(hub)
    assert await forge.read_file(REPO, "AGENTS.md", HEAD_SHA) is None
    with pytest.raises(ForgeNotFound):
        await forge.read_file(REPO, "AGENTS.md", BASE_SHA)


@pytest.mark.parametrize(
    "overrides",
    [
        {"sha": "f" * 40},
        {"path": "other.md"},
        {"type": "symlink"},
        {"encoding": "none"},
        {"content": "!!! not base64"},
    ],
)
async def test_github_content_not_matching_tree_refused(overrides):
    hub = Hub()
    hub.tree(HEAD_SHA, {"AGENTS.md": "x\n"})
    hub.content(HEAD_SHA, "AGENTS.md", "x\n", **overrides)
    with pytest.raises(ForgePermanentError):
        await make_forge(hub).read_file(REPO, "AGENTS.md", HEAD_SHA)


async def test_github_non_utf8_content_decoded_with_replacement():
    hub = Hub()
    hub.tree(HEAD_SHA, {"AGENTS.md": b"caf\xe9\n"})
    assert await make_forge(hub).read_file(REPO, "AGENTS.md", HEAD_SHA) == "caf\ufffd\n"


async def test_path_url_quoting():
    path = "docs a/#1?x=%2e&é/AGENTS.md"
    hub = Hub()
    hub.tree(HEAD_SHA, {path: "x\n"})
    forge = make_forge(hub)
    assert await forge.read_file(REPO, path, HEAD_SHA) == "x\n"
    sent = hub.requests[-1].url
    assert sent.raw_path.split(b"?")[0] == (
        b"/repos/octo/sandbox/contents/docs%20a/%231%3Fx%3D%252e%26%C3%A9/AGENTS.md"
    )
    assert dict(sent.params) == {"ref": HEAD_SHA}


@pytest.mark.parametrize("path", ["../AGENTS.md", "a/./AGENTS.md", "a//AGENTS.md", "/AGENTS.md"])
async def test_github_dot_segment_paths_never_requested(path):
    hub = Hub()
    hub.tree(HEAD_SHA, {path: "x\n"})
    with pytest.raises(ForgePermanentError):
        await make_forge(hub).read_file(REPO, path, HEAD_SHA)
    assert hub.content_reads() == []


@pytest.mark.parametrize("repo", [("..", "sandbox"), ("octo", ".."), ("octo", ".")])
async def test_github_dot_repository_names_refused(repo):
    hub = Hub()
    forge = make_forge(hub)
    with pytest.raises(ForgePermanentError):
        await forge.list_tree(RepoRef(owner=repo[0], name=repo[1]), HEAD_SHA)
    assert hub.requests == []


async def test_github_get_pr_head_sha_and_commit():
    hub = Hub()
    hub.route("GET", "/pulls/7", fixture("pull.json"))
    hub.route("GET", f"/git/commits/{HEAD_SHA}", fixture("commit.json"))
    forge = make_forge(hub)
    assert await forge.get_pr_head_sha(REPO, 7) == HEAD_SHA
    assert await forge.get_commit(REPO, HEAD_SHA) == ((BASE_SHA,), "e" * 40)


async def test_github_get_ref_sha_present_absent_and_quoted():
    hub = Hub()
    hub.route("GET", "/git/ref/heads/main", fixture("ref.json"))
    hub.route("GET", "/git/ref/heads/a/b%23c", httpx.Response(404))
    forge = make_forge(hub)
    assert await forge.get_ref_sha(REPO, "main") == DEFAULT_SHA
    assert await forge.get_ref_sha(REPO, "a/b#c") is None


@pytest.mark.parametrize(
    "reply",
    [
        [fixture("ref.json")],
        {"ref": "refs/heads/mainline", "object": {"sha": DEFAULT_SHA}},
    ],
)
async def test_github_get_ref_sha_rejects_prefix_matches(reply):
    hub = Hub()
    hub.route("GET", "/git/ref/heads/main", reply)
    with pytest.raises(ForgePermanentError):
        await make_forge(hub).get_ref_sha(REPO, "main")


@pytest.mark.parametrize("branch", ["-x", "a/../b", ""])
async def test_github_unsafe_branch_never_requested(branch):
    hub = Hub()
    with pytest.raises(ContextProofError):
        await make_forge(hub).get_ref_sha(REPO, branch)
    assert hub.requests == []


async def test_github_compare_paths_without_rename_detection():
    files = [
        {"filename": "b.md", "status": "renamed", "previous_filename": "a.md"},
        {"filename": "c.md", "status": "modified"},
        {"filename": "d.md", "status": "unchanged"},
    ]
    hub = Hub()
    hub.route(
        "GET", f"/compare/{BASE_SHA}...{HEAD_SHA}", fixture("compare.json") | {"files": files}
    )
    changes, truncated = await make_forge(hub).compare_paths(REPO, BASE_SHA, HEAD_SHA)
    assert [(c.path, c.status, c.previous_path) for c in changes] == [
        ("a.md", "removed", None),
        ("b.md", "added", None),
        ("c.md", "modified", None),
        ("d.md", "modified", None),
    ]
    assert not truncated


@pytest.mark.parametrize(("count", "expected"), [(299, False), (300, True), (301, True)])
async def test_github_compare_paths_truncation(count, expected):
    """GitHub lists at most 300 files, so a full list cannot be told from a cut one."""
    files = [file_entry(number) for number in range(count)]
    hub = Hub()
    hub.route(
        "GET", f"/compare/{BASE_SHA}...{HEAD_SHA}", fixture("compare.json") | {"files": files}
    )
    _, truncated = await make_forge(hub).compare_paths(REPO, BASE_SHA, HEAD_SHA)
    assert truncated is expected


async def test_github_compare_paths_requires_file_list():
    hub = Hub()
    hub.route("GET", f"/compare/{BASE_SHA}...{HEAD_SHA}", {"merge_base_commit": {"sha": BASE_SHA}})
    with pytest.raises(ForgePermanentError):
        await make_forge(hub).compare_paths(REPO, BASE_SHA, HEAD_SHA)


@pytest.mark.parametrize("ref", ["main", "../x", "-x", "a" * 39])
async def test_github_compare_paths_requires_full_shas(ref):
    hub = Hub()
    with pytest.raises(ForgePermanentError):
        await make_forge(hub).compare_paths(REPO, ref, HEAD_SHA)
    assert hub.requests == []


# Pull request, comment and status lookups


async def test_github_repair_pr_lookup_same_repo_regex_only():
    hub = Hub()
    others = [p for p in fixture("pulls_open.json") if p["number"] != 23]
    hub.route("GET", "/pulls", others)
    forge = make_forge(hub)
    assert await forge.find_open_prs_by_head_prefix(REPO, "contextproof/repair/pr-7-") == ()
    assert listing(hub).url.params["state"] == "open"


async def test_github_repair_pr_lookup_returns_same_repo_match():
    hub = Hub()
    hub.route("GET", "/pulls", fixture("pulls_open.json"))
    found = await make_forge(hub).find_open_prs_by_head_prefix(REPO, "contextproof/repair/pr-7-")
    assert found == ("https://github.com/octo/sandbox/pull/23",)


async def test_github_repair_pr_lookup_reads_later_pages():
    fork, match = fixture("pulls_open.json")[0], fixture("pulls_open.json")[2]
    hub = Hub()
    hub.route("GET", "/pulls", [fork] * PAGE, [match])
    found = await make_forge(hub).find_open_prs_by_head_prefix(REPO, "contextproof/repair/pr-7-")
    assert found == (match["html_url"],)


async def test_github_open_pr_pagination_cap(caplog):
    hub = Hub()
    hub.route("GET", "/pulls", [fixture("pulls_open.json")[0]] * PAGE)
    found = await make_forge(hub).find_open_prs_by_head_prefix(REPO, "contextproof/repair/pr-7-")
    assert found == ()
    assert hub.paths().count("/pulls") == MAX_PAGES
    assert "page limit" in caplog.text


async def test_github_find_open_pr_by_head_same_repo_exact_branch():
    """GitHub ignores a head filter it cannot parse, so every result is checked again."""
    hub = Hub()
    hub.route("GET", "/pulls", fixture("pulls_open.json"))
    forge = make_forge(hub)
    url = await forge.find_open_pr_by_head(REPO, "contextproof/repair/pr-7-abcdef0", BASE)
    assert url == "https://github.com/octo/sandbox/pull/23"
    assert listing(hub).url.params["head"] == "octo:contextproof/repair/pr-7-abcdef0"
    assert listing(hub).url.params["state"] == "open"
    for foreign in ("contextproof/repair/pr-7-1234567", "contextproof/repair/pr-7-0000000"):
        assert await forge.find_open_pr_by_head(REPO, foreign, BASE) is None
    assert await forge.find_open_pr_by_head(REPO, "contextproof/repair/pr-7-abc", BASE) is None


async def test_github_repository_names_compare_without_case():
    hub = Hub()
    pull = fixture("pulls_open.json")[2]
    pull["head"]["repo"]["full_name"] = "Octo/Sandbox"
    hub.route("GET", "/pulls", [pull])
    url = await make_forge(hub).find_open_pr_by_head(REPO, pull["head"]["ref"], BASE)
    assert url == pull["html_url"]


async def test_github_find_comment_by_marker():
    hub = Hub()
    hub.route("GET", "/issues/7/comments", fixture("comments.json"))
    found = await make_forge(hub).find_comment_by_marker(REPO, 7, MARKER)
    assert found == ("13", f"{MARKER}\n### ContextProof: old report")


async def test_comment_pagination_cap(caplog):
    page = [comment(1, "noise"), comment(2, None)] * (PAGE // 2)
    hub = Hub()
    hub.route("GET", "/issues/7/comments", page)
    assert await make_forge(hub).find_comment_by_marker(REPO, 7, MARKER) is None
    assert hub.paths().count("/issues/7/comments") == MAX_PAGES
    assert "page limit" in caplog.text


async def test_github_comment_search_stops_at_first_match():
    hub = Hub()
    hub.route("GET", "/issues/7/comments", fixture("comments.json") * 34)
    await make_forge(hub).find_comment_by_marker(REPO, 7, MARKER)
    assert hub.paths().count("/issues/7/comments") == 1


async def test_github_get_status_newest_per_context():
    hub = Hub()
    hub.route("GET", f"/commits/{HEAD_SHA}/statuses", fixture("statuses.json"))
    forge = make_forge(hub)
    assert await forge.get_status(REPO, HEAD_SHA, "contextproof/memory") == ("failure", "newest")
    assert await forge.get_status(REPO, HEAD_SHA, "contextproof/policy-guard") == ("success", "")
    assert await forge.get_status(REPO, HEAD_SHA, "contextproof/other") is None


# Authorship (AC9): anyone can post the marker or open a PR from a repair branch


@pytest.mark.parametrize("author", [OTHER, None])
async def test_comment_marker_requires_agent_author(author):
    foreign = comment(1, f"{MARKER}\nforged", author)
    hub = Hub()
    hub.route("GET", "/issues/7/comments", [foreign])
    assert await make_forge(hub).find_comment_by_marker(REPO, 7, MARKER) is None

    oldest, newer = comment(2, f"{MARKER}\nfirst"), comment(3, f"{MARKER}\nsecond")
    hub.route("GET", "/issues/7/comments", [foreign, oldest, newer])
    found = await make_forge(hub).find_comment_by_marker(REPO, 7, MARKER)
    assert found == ("2", f"{MARKER}\nfirst")


async def test_comment_marker_author_matched_by_id_not_login():
    impostor = comment(1, MARKER, {"id": OTHER["id"], "login": AGENT["login"]})
    hub = Hub()
    hub.route("GET", "/issues/7/comments", [impostor])
    assert await make_forge(hub).find_comment_by_marker(REPO, 7, MARKER) is None


@pytest.mark.parametrize("author", [OTHER, None])
async def test_repair_pr_lookup_requires_agent_author(author):
    match = fixture("pulls_open.json")[2]
    hub = Hub()
    hub.route("GET", "/pulls", [match | {"user": author}])
    assert await make_forge(hub).find_open_prs_by_head_prefix(REPO, REPAIR_PREFIX) == ()

    own = match | {"html_url": "https://github.com/octo/sandbox/pull/30"}
    hub.route("GET", "/pulls", [match | {"user": author}, own])
    found = await make_forge(hub).find_open_prs_by_head_prefix(REPO, REPAIR_PREFIX)
    assert found == (own["html_url"],)


@pytest.mark.parametrize("author", [OTHER, None, OTHER | {"login": AGENT["login"]}])
async def test_find_open_pr_by_head_requires_agent_author(author):
    """Reconciliation must never report another user's pull request as the agent's."""
    match = fixture("pulls_open.json")[2]
    branch = match["head"]["ref"]
    hub = Hub()
    hub.route("GET", "/pulls", [match | {"user": author}])
    assert await make_forge(hub).find_open_pr_by_head(REPO, branch, BASE) is None

    own = match | {"html_url": "https://github.com/octo/sandbox/pull/30"}
    hub.route("GET", "/pulls", [match | {"user": author}, own])
    assert await make_forge(hub).find_open_pr_by_head(REPO, branch, BASE) == own["html_url"]


async def test_find_open_pr_by_head_requires_planned_base():
    """The same repair branch aimed at another base is not the planned pull request."""
    match = fixture("pulls_open.json")[2]
    branch, base = match["head"]["ref"], match["base"]["ref"]
    elsewhere = match | {"base": {"ref": "main"}, "html_url": "https://github.com/o/r/pull/9"}
    hub = Hub()
    hub.route("GET", "/pulls", [elsewhere])
    forge = make_forge(hub)
    assert await forge.find_open_pr_by_head(REPO, branch, base) is None

    hub.route("GET", "/pulls", [elsewhere, match])
    assert await forge.find_open_pr_by_head(REPO, branch, base) == match["html_url"]


async def test_get_user_called_once_per_process():
    hub = Hub()
    hub.route("GET", "/issues/7/comments", fixture("comments.json"))
    hub.route("GET", "/pulls", fixture("pulls_open.json"))
    forge = make_forge(hub)
    assert hub.requests == []  # read on first use, not at construction
    await asyncio.gather(
        forge.find_comment_by_marker(REPO, 7, MARKER),
        forge.find_open_prs_by_head_prefix(REPO, REPAIR_PREFIX),
        forge.find_open_pr_by_head(REPO, "contextproof/repair/pr-7-abcdef0", BASE),
    )
    await forge.find_comment_by_marker(REPO, 7, MARKER)
    identity = [r for r in hub.requests if r.url.path.endswith("/user")]
    assert [str(r.url) for r in identity] == ["https://api.github.com/user"]
    assert identity[0].headers["authorization"] == f"Bearer {TOKEN}"


async def test_github_failed_identity_read_is_not_cached():
    hub = Hub()
    hub.routes[("GET", "/user", None)] = [httpx.Response(502), AGENT]
    hub.route("GET", "/issues/7/comments", fixture("comments.json"))
    forge = make_forge(hub)
    with pytest.raises(ForgeRetryableError):
        await forge.find_comment_by_marker(REPO, 7, MARKER)
    assert await forge.find_comment_by_marker(REPO, 7, MARKER) is not None


@pytest.mark.parametrize("reply", [{}, {"id": "4001"}, {"id": True}, {"id": None}])
async def test_github_malformed_identity_is_permanent(reply):
    hub = Hub()
    hub.routes[("GET", "/user", None)] = [reply]
    with pytest.raises(ForgePermanentError):
        await make_forge(hub).find_open_prs_by_head_prefix(REPO, REPAIR_PREFIX)
    assert hub.paths().count("/pulls") == 0


# Errors


def status_hub(reply: object) -> Hub:
    hub = Hub()
    hub.route("GET", "/pulls/7", reply)
    return hub


async def failure(reply: object) -> Exception:
    with pytest.raises(Exception) as caught:
        await make_forge(status_hub(reply)).get_pr_head_sha(REPO, 7)
    return caught.value


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr("contextproof_agent.forge.github.time.time", lambda: NOW)


async def test_rate_limit_403_retryable(clock):
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(NOW) + 42)}
    error = await failure(httpx.Response(403, headers=headers))
    assert isinstance(error, ForgeRetryableError)
    assert (error.status, error.retry_after_s) == (403, 42.0)


@pytest.mark.parametrize(
    ("status", "headers", "message", "delay"),
    [
        (403, {"retry-after": "30"}, "Forbidden", 30.0),
        (403, {}, "You have exceeded a secondary rate limit.", None),
        (403, {}, "You have triggered an abuse detection mechanism.", None),
        (429, {"retry-after": "7"}, "slow down", 7.0),
        (429, {}, "slow down", None),
        (429, {"retry-after": "soon"}, "slow down", None),
        (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1"}, "limit", 0.0),
        (500, {}, "boom", None),
        (502, {}, "boom", None),
        (503, {"retry-after": "5"}, "boom", 5.0),
    ],
)
async def test_github_retryable_statuses(clock, status, headers, message, delay):
    reply = httpx.Response(status, headers=headers, json={"message": message})
    error = await failure(reply)
    assert isinstance(error, ForgeRetryableError)
    assert (error.status, error.retry_after_s) == (status, delay)


@pytest.mark.parametrize("status", [301, 400, 401, 403, 409, 410, 422])
async def test_github_permanent_statuses(status):
    headers = {"x-ratelimit-remaining": "4999", "location": "https://evil.example.invalid/"}
    error = await failure(httpx.Response(status, headers=headers, json={"message": "no"}))
    assert type(error) is ForgePermanentError
    assert error.status == status


async def test_github_404_is_not_found():
    error = await failure(httpx.Response(404))
    assert isinstance(error, ForgeNotFound)
    assert error.status == 404


@pytest.mark.parametrize(
    "exception",
    [
        httpx.ConnectTimeout("timed out"),
        httpx.ReadTimeout("timed out"),
        httpx.ConnectError("refused"),
        httpx.RemoteProtocolError("closed"),
    ],
)
async def test_github_transport_failures_retryable(exception):
    error = await failure(exception)
    assert isinstance(error, ForgeRetryableError)
    assert error.retry_after_s is None


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, content=b"<html>not json"),
        httpx.Response(200, content=b""),
        [],
        {"html_url": "u"},
        {"head": "not an object", "html_url": "u"},
        {"head": {"ref": "x", "sha": "short", "repo": None}, "html_url": "u"},
    ],
)
async def test_github_malformed_responses_are_permanent(reply):
    error = await failure(reply)
    assert type(error) is ForgePermanentError
    assert "malformed" in str(error)


async def test_github_unknown_file_status_is_malformed():
    hub = snapshot_hub(files=[file_entry(0, status="teleported")])
    with pytest.raises(ForgePermanentError):
        await take_snapshot(hub)


async def test_github_egress_block_is_not_reclassified():
    hub = Hub()
    egress = EgressClient(DEFAULT_ALLOWED_HOSTS, transport=httpx.MockTransport(hub))
    forge = GitHubForge(egress, TOKEN, api_base="https://evil.example.invalid")
    with pytest.raises(EgressBlocked):
        await forge.get_pr_head_sha(REPO, 7)
    assert hub.requests == []


def _chain(error: BaseException | None) -> str:
    seen = []
    while error is not None:
        seen.append(f"{error!r} {error} {getattr(error, 'context', '')}")
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return " ".join(seen)


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(401, json={"message": f"bad token {TOKEN}"}),
        httpx.Response(403, json={"message": f"secondary rate limit {TOKEN}"}),
        httpx.Response(404, json={"message": TOKEN}),
        httpx.Response(500, content=TOKEN.encode()),
        httpx.Response(200, json={"head": TOKEN}),
        httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}'"),
    ],
)
async def test_token_never_in_errors(reply, caplog):
    error = await failure(reply)
    assert TOKEN not in _chain(error)
    assert TOKEN not in caplog.text
    assert TOKEN not in repr(make_forge(Hub()))
