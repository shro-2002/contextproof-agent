"""GitHubForge writes (WP-20) against a stubbed transport; no request leaves the process."""

import ast
import base64
import json
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from contextproof_agent.config import Settings
from contextproof_agent.domain.errors import ForgePermanentError, PolicyViolation
from contextproof_agent.forge import github
from contextproof_agent.forge.factory import make_forge as factory_forge
from contextproof_agent.forge.github import GitHubForge
from contextproof_agent.security.egress import DEFAULT_ALLOWED_HOSTS, EgressClient
from tests.helpers.builders import HEAD_SHA
from tests.unit.forge.test_github_reads import (
    AGENT,
    MARKER,
    OTHER,
    REPO,
    SYMLINK,
    TOKEN,
    Hub,
    fixture,
    make_forge,
)

API = "https://api.github.com/repos/octo/sandbox"
BRANCH = "contextproof/repair/pr-7-bbbbbbb"
TREE_SHA = "e" * 40
NEW_TREE = "7" * 40
COMMIT_SHA = "8" * 40
BLOBS = ("5" * 40, "6" * 40)
FILES = {"AGENTS.md": "new agents\n", "docs/CLAUDE.md": "new claude\n"}
MESSAGE = "docs(agents): repair 2 stale instruction entries [contextproof]"
BASE_TREE = {
    "AGENTS.md": "old agents\n",
    "docs/CLAUDE.md": ("100755", "old claude\n", None),
    "link.md": (SYMLINK, "target", None),
}


def branch_hub() -> Hub:
    hub = Hub()
    hub.route("GET", f"/git/commits/{HEAD_SHA}", fixture("commit.json"))
    hub.tree(HEAD_SHA, BASE_TREE)
    hub.route("POST", "/git/blobs", *({"sha": sha} for sha in BLOBS))
    hub.route("POST", "/git/trees", {"sha": NEW_TREE})
    hub.route("POST", "/git/commits", {"sha": COMMIT_SHA})
    hub.route("POST", "/git/refs", {"ref": f"refs/heads/{BRANCH}"})
    return hub


def bodies(hub: Hub, method: str = "POST") -> list[dict]:
    return [json.loads(r.content) for r in hub.requests if r.method == method]


async def create(hub: Hub, files: dict[str, str] = FILES, branch: str = BRANCH) -> str:
    return await make_forge(hub).create_repair_branch(REPO, branch, HEAD_SHA, files, MESSAGE)


async def test_create_repair_branch_single_ref_post():
    hub = branch_hub()
    assert await create(hub) == COMMIT_SHA
    assert hub.paths("POST") == [
        "/git/blobs", "/git/blobs", "/git/trees", "/git/commits", "/git/refs"]  # fmt: skip
    assert hub.requests[-1].url.path.endswith("/git/refs")
    first, second, tree, commit, ref = bodies(hub)
    assert [base64.b64decode(b["content"]).decode() for b in (first, second)] == list(
        FILES.values()
    )
    assert first["encoding"] == "base64"
    assert tree == {
        "base_tree": TREE_SHA,
        "tree": [
            {"path": "AGENTS.md", "mode": "100644", "type": "blob", "sha": BLOBS[0]},
            {"path": "docs/CLAUDE.md", "mode": "100755", "type": "blob", "sha": BLOBS[1]},
        ],
    }
    assert commit == {"message": MESSAGE, "tree": NEW_TREE, "parents": [HEAD_SHA]}
    assert ref == {"ref": f"refs/heads/{BRANCH}", "sha": COMMIT_SHA}


@pytest.mark.parametrize("failing", ["/git/blobs", "/git/trees", "/git/commits"])
async def test_github_failed_step_creates_no_ref(failing):
    hub = branch_hub()
    hub.route("POST", failing, httpx.Response(422, json={"message": "no"}))
    with pytest.raises(ForgePermanentError):
        await create(hub)
    assert "/git/refs" not in hub.paths("POST")


async def test_github_existing_branch_is_never_overwritten():
    hub = branch_hub()
    exists = httpx.Response(422, json={"message": "Reference already exists"})
    hub.route("POST", "/git/refs", exists)
    with pytest.raises(ForgePermanentError) as caught:
        await create(hub)
    assert caught.value.status == 422
    assert {r.method for r in hub.requests} == {"GET", "POST"}
    assert hub.requests[-1].url.path.endswith("/git/refs")


@pytest.mark.parametrize(
    "branch",
    ["main", "refs/heads/main", "contextproof/../main", "feature/contextproof/x", "contextproof/"],
)
async def test_github_branch_outside_agent_namespace_refused(branch):
    hub = branch_hub()
    with pytest.raises(PolicyViolation):
        await create(hub, branch=branch)
    assert hub.requests == []


@pytest.mark.parametrize("base_sha", ["main", "a" * 39, "-x"])
async def test_github_base_must_be_a_full_sha(base_sha):
    hub = branch_hub()
    with pytest.raises(PolicyViolation):
        await make_forge(hub).create_repair_branch(REPO, BRANCH, base_sha, FILES, MESSAGE)
    assert hub.requests == []


@pytest.mark.parametrize("path", ["new.md", "link.md", ".github/workflows/new.yml"])
async def test_github_only_existing_regular_files_written(path):
    hub = branch_hub()
    with pytest.raises(PolicyViolation):
        await create(hub, files=FILES | {path: "x\n"})
    assert hub.paths("POST") == []


async def test_github_non_utf8_base_file_never_rewritten():
    hub = branch_hub()
    hub.tree(HEAD_SHA, {"AGENTS.md": b"caf\xe9\n"})
    with pytest.raises(PolicyViolation):
        await create(hub, files={"AGENTS.md": "new\n"})
    assert hub.paths("POST") == []


async def test_github_malformed_write_response_stops_the_sequence():
    hub = branch_hub()
    hub.route("POST", "/git/blobs", {"sha": "not-a-sha"})
    with pytest.raises(ForgePermanentError):
        await create(hub)
    assert hub.paths("POST") == ["/git/blobs"]


async def test_github_open_pull_request():
    hub = Hub()
    url = "https://github.com/octo/sandbox/pull/40"
    hub.route("POST", "/pulls", {"html_url": url, "number": 40})
    opened = await make_forge(hub).open_pull_request(REPO, BRANCH, "feature", "Title", "Body")
    assert opened == url
    assert bodies(hub) == [{"head": BRANCH, "base": "feature", "title": "Title", "body": "Body"}]


def sent_writes(hub: Hub) -> list[tuple[str, str]]:
    return [(r.method, str(r.url)) for r in hub.requests if r.method != "GET"]


async def test_upsert_comment_patch_vs_post():
    """The exact paths of API_CONTRACTS section 7; any other request is unstubbed and fails."""
    body = f"{MARKER}\n### new report"
    hub = Hub()
    hub.route("GET", "/issues/7/comments", fixture("comments.json"))
    hub.route("PATCH", "/issues/comments/13", {"id": 13, "body": body})
    assert await make_forge(hub).upsert_comment(REPO, 7, MARKER, body) == "13"
    assert sent_writes(hub) == [("PATCH", f"{API}/issues/comments/13")]
    assert bodies(hub, "PATCH") == [{"body": body}]

    hub = Hub()
    hub.route("GET", "/issues/7/comments", fixture("comments.json")[:2])
    hub.route("POST", "/issues/7/comments", {"id": 99, "body": body})
    assert await make_forge(hub).upsert_comment(REPO, 7, MARKER, body) == "99"
    assert sent_writes(hub) == [("POST", f"{API}/issues/7/comments")]
    assert bodies(hub) == [{"body": body}]


async def test_github_comment_update_path_is_exact():
    """GitHub's documented path, which names no issue number (API_CONTRACTS section 7)."""
    hub = Hub()
    hub.route("GET", "/issues/7/comments", fixture("comments.json"))
    hub.route("PATCH", "/issues/comments/13", {"id": 13, "body": "b"})
    await make_forge(hub).upsert_comment(REPO, 7, MARKER, f"{MARKER}\n")
    assert sent_writes(hub) == [("PATCH", f"{API}/issues/comments/13")]


@pytest.mark.parametrize("author", [OTHER, None])
async def test_upsert_never_edits_foreign_marked_comment(author):
    body = f"{MARKER}\n### report"
    foreign = {"id": 5, "body": f"{MARKER}\nforged", "user": author}
    hub = Hub()
    hub.route("GET", "/issues/7/comments", [foreign])
    hub.route("POST", "/issues/7/comments", {"id": 99, "body": body})
    assert await make_forge(hub).upsert_comment(REPO, 7, MARKER, body) == "99"
    assert sent_writes(hub) == [("POST", f"{API}/issues/7/comments")]

    hub = Hub()
    own = {"id": 6, "body": f"{MARKER}\nold", "user": AGENT}
    hub.route("GET", "/issues/7/comments", [foreign, own])
    hub.route("PATCH", "/issues/comments/6", {"id": 6, "body": body})
    assert await make_forge(hub).upsert_comment(REPO, 7, MARKER, body) == "6"
    assert sent_writes(hub) == [("PATCH", f"{API}/issues/comments/6")]


async def test_github_upsert_writes_nothing_without_an_identity():
    hub = Hub()
    hub.routes[("GET", "/user", None)] = [httpx.Response(401)]
    with pytest.raises(ForgePermanentError):
        await make_forge(hub).upsert_comment(REPO, 7, MARKER, f"{MARKER}\n")
    assert sent_writes(hub) == []


async def test_github_upsert_does_not_post_when_the_search_fails():
    hub = Hub()
    hub.route("GET", "/issues/7/comments", httpx.Response(500))
    with pytest.raises(Exception, match="500"):
        await make_forge(hub).upsert_comment(REPO, 7, MARKER, f"{MARKER}\n")
    assert {r.method for r in hub.requests} == {"GET"}


@pytest.mark.parametrize(("length", "sent"), [(10, 10), (140, 140), (200, 140)])
async def test_github_set_status_description_capped(length, sent):
    hub = Hub()
    hub.route("POST", f"/statuses/{HEAD_SHA}", {"id": 1})
    forge = make_forge(hub)
    await forge.set_status(REPO, HEAD_SHA, "contextproof/memory", "success", "d" * length)
    assert bodies(hub) == [
        {"state": "success", "context": "contextproof/memory", "description": "d" * sent}
    ]


async def test_github_status_needs_a_full_sha():
    hub = Hub()
    with pytest.raises(ForgePermanentError):
        await make_forge(hub).set_status(REPO, "main", "contextproof/memory", "success", "d")
    assert hub.requests == []


async def test_github_writes_are_not_retried():
    hub = Hub()
    hub.route("POST", "/pulls", httpx.Response(502))
    with pytest.raises(Exception, match="502"):
        await make_forge(hub).open_pull_request(REPO, BRANCH, "feature", "T", "B")
    assert len(hub.requests) == 1


async def test_github_write_errors_never_carry_the_token():
    hub = branch_hub()
    hub.route("POST", "/git/refs", httpx.Response(403, json={"message": TOKEN}))
    with pytest.raises(ForgePermanentError) as caught:
        await create(hub)
    assert TOKEN not in f"{caught.value} {caught.value.context}"


# No destructive surface (REG SECF-06, THREAT_MODEL T07)

DESTRUCTIVE = ("merge", "delete", "close", "force", "label", "approve", "update_ref")


async def test_no_destructive_endpoints():
    public = {name for name in dir(GitHubForge) if not name.startswith("__")}
    assert not [n for n in public if any(word in n.lower() for word in DESTRUCTIVE)]
    source = Path(github.__file__).read_text()
    literals = [
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    assert not {"DELETE", "PUT"} & set(literals)
    for fragment in ("/merge", "/merges", "force", "/labels", "/reviews", "/git/refs/"):
        assert not [text for text in literals if fragment in text and "\n" not in text]


async def test_github_every_write_uses_only_the_listed_endpoints():
    hub = branch_hub()
    hub.route("POST", "/pulls", {"html_url": "u"})
    hub.route("GET", "/issues/7/comments", fixture("comments.json"))
    hub.route("PATCH", "/issues/comments/13", {"id": 13, "body": "b"})
    hub.route("POST", f"/statuses/{HEAD_SHA}", {"id": 1})
    await create(hub)
    forge = make_forge(hub)
    await forge.open_pull_request(REPO, BRANCH, "feature", "T", "B")
    await forge.upsert_comment(REPO, 7, MARKER, f"{MARKER}\n")
    await forge.set_status(REPO, HEAD_SHA, "contextproof/memory", "success", "d")
    written = [(r.method, r.url.path.removeprefix("/repos/octo/sandbox")) for r in hub.requests]
    assert sorted({w for w in written if w[0] != "GET"}) == [
        ("PATCH", "/issues/comments/13"),
        ("POST", "/git/blobs"),
        ("POST", "/git/commits"),
        ("POST", "/git/refs"),
        ("POST", "/git/trees"),
        ("POST", "/pulls"),
        ("POST", f"/statuses/{HEAD_SHA}"),
    ]
    assert all("force" not in body for body in bodies(hub))


# Factory


def test_github_factory_resolves():
    settings = Settings(
        mode="github", github_token=SecretStr(TOKEN), repo_allowlist=(REPO.full_name,)
    )
    egress = EgressClient(DEFAULT_ALLOWED_HOSTS)
    forge = factory_forge(settings, egress=egress, db=None, inflight=None)
    assert isinstance(forge, GitHubForge)
    assert forge.name == "github"
    assert TOKEN not in repr(forge)
