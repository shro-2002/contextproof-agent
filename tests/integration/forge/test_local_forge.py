"""WP-14: LocalForge, its factory and `contextproof local open-pr` on real git repositories."""

import argparse
from pathlib import Path

import httpx
import pytest

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.cli import local as local_cli
from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import ForgeNotFound, ForgePermanentError, PolicyViolation
from contextproof_agent.domain.models import ChangedFile, RepoRef, Trigger
from contextproof_agent.forge.factory import local_repo_dirs, make_forge
from contextproof_agent.forge.local import LocalForge
from contextproof_agent.runtime.wiring import build_runtime
from contextproof_agent.server.app import create_app
from contextproof_agent.store.db import Database
from tests.helpers.builders import INSTRUCTIONS, SECRET
from tests.helpers.git_repo import Commit, make_git_repo
from tests.helpers.scripted_provider import ScriptedProvider

REPO = RepoRef(owner="local", name="demo-repo")
ONE_MB = 1024 * 1024
POLICY = ".contextproof/policy.yml"
BRANCH = "contextproof/repair/pr-1-abc1234"
HISTORY = (
    Commit("main", {"AGENTS.md": "base\n", "src/app.py": "a = 1\n", POLICY: "version: 1\n"}),
    Commit("feature", {"AGENTS.md": "head\n", "src/new.py": "b = 2\n"}, start="main"),
    Commit("main", {"AGENTS.md": "moved\n", POLICY: "version: 1\nowners: []\n"}),
    Commit("release", {POLICY: "version: 1\nblock_on_stale: true\n"}, start="main"),
)
SCRIPT = "#!/bin/sh\n" + "echo test\n" * 10
# The skeleton scenario on a real repository: the documented script moves.
RENAMED_SCRIPT = (
    Commit("main", {"AGENTS.md": INSTRUCTIONS, "scripts/test.sh": SCRIPT}),
    Commit("feature", {"scripts/test.sh": None, "tools/test.sh": SCRIPT}, start="main"),
)


async def not_engaged() -> tuple[bool, int]:
    return False, 0


@pytest.fixture
async def repo(tmp_path):
    return await make_git_repo(tmp_path, HISTORY)


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "forge.db")
    database.migrate()
    yield database
    database.close()


def forge_for(db: Database, repo) -> LocalForge:
    return LocalForge(db, {REPO.full_name: repo.path}, InFlightRegistry(not_engaged))


def trigger(repo, base: str = "main", head: str = "feature") -> Trigger:
    return Trigger(
        repo=REPO, delivery_id="local-1", pr_number=1,
        base_sha=repo.heads[base], head_sha=repo.heads[head], base_ref=base, head_ref=head,
        head_repo_full_name=REPO.full_name, default_branch="main",
    )  # fmt: skip


async def snapshot(db, repo, **kwargs):
    return await forge_for(db, repo).snapshot(trigger(repo, **kwargs), max_diff_chars=60_000)


async def test_snapshot_reads_base_side_at_merge_base(db, repo):
    taken = await snapshot(db, repo)

    assert taken.merge_base_sha == await repo.git("merge-base", "main", "feature")
    assert taken.merge_base_sha != repo.heads["main"]
    assert taken.instruction_files_base == {"AGENTS.md": "base\n"}
    assert taken.instruction_files_head == {"AGENTS.md": "head\n"}
    assert taken.default_branch_sha == repo.heads["main"]
    assert taken.changed_files == (
        ChangedFile(path="AGENTS.md", status="modified", previous_path=None),
        ChangedFile(path="src/new.py", status="added", previous_path=None),
    )
    assert taken.diff_excerpt.startswith("diff --git a/AGENTS.md b/AGENTS.md\n")
    assert "+b = 2" in taken.diff_excerpt
    assert (taken.diff_truncated, taken.changeset_too_large) == (False, False)


async def test_policy_from_default_branch_for_non_default_base(db, repo):
    taken = await snapshot(db, repo, base="release")

    assert taken.policy_file == "version: 1\nowners: []\n"


async def test_policy_target_files_read_at_default_tip(db, repo, monkeypatch):
    rule = argparse.Namespace(file="AGENTS.md")
    monkeypatch.setattr(
        "contextproof_agent.forge.local.load_policy",
        lambda text: argparse.Namespace(rules=(rule,)),
    )

    assert (await snapshot(db, repo)).policy_target_files == {"AGENTS.md": "moved\n"}


async def test_rename_is_reported_with_both_paths(db, tmp_path):
    body = "line\n" * 20
    spec = (
        Commit("main", {"old.py": body}),
        Commit("feature", {"old.py": None, "new.py": body}, start="main"),
    )
    renamed = await make_git_repo(tmp_path, spec)

    taken = await snapshot(db, renamed)
    forge = forge_for(db, renamed)
    plain, truncated = await forge.compare_paths(
        REPO, renamed.heads["main"], renamed.heads["feature"]
    )

    assert taken.changed_files == (
        ChangedFile(path="new.py", status="renamed", previous_path="old.py"),
    )
    assert "rename from old.py" in taken.diff_excerpt
    assert [(c.path, c.status) for c in plain] == [("new.py", "added"), ("old.py", "removed")]
    assert truncated is False


async def test_every_instruction_path_reaches_the_snapshot(db, tmp_path):
    many = {f"pkg{number:02}/AGENTS.md": "x\n" for number in range(25)}
    unsafe = "has space/AGENTS.md"
    huge = "huge/CLAUDE.md"
    files = many | {unsafe: "u\n", huge: "x" * (ONE_MB + 1), "vendor/AGENTS.md": "v\n"}
    spec = (Commit("main", files), Commit("feature", {"a.txt": "a\n"}, start="main"))
    wide = await make_git_repo(tmp_path, spec)

    taken = await snapshot(db, wide)

    assert set(taken.instruction_files_head) == set(many) | {unsafe}
    assert set(taken.instruction_files_base) == set(many) | {unsafe}
    assert taken.oversized_files == (huge,)
    forge = forge_for(db, wide)
    assert await forge.read_file(REPO, huge, wide.heads["main"]) is None


async def test_oversized_policy_file_is_reported(db, tmp_path):
    spec = (Commit("main", {POLICY: "#" * (ONE_MB + 1)}), Commit("feature", {}, start="main"))
    big = await make_git_repo(tmp_path, spec)

    taken = await snapshot(db, big)

    assert (taken.policy_file, taken.oversized_files) == (None, (POLICY,))


async def test_changeset_too_large_flag(db, repo, monkeypatch):
    monkeypatch.setattr("contextproof_agent.forge.local.MAX_CHANGED_FILES", 1)

    taken = await snapshot(db, repo)

    assert taken.changeset_too_large is True
    assert (taken.diff_excerpt, taken.diff_truncated) == ("", True)
    assert taken.instruction_files_head == {"AGENTS.md": "head\n"}


async def test_reads(db, repo):
    forge = forge_for(db, repo)
    head = repo.heads["feature"]

    assert await forge.read_file(REPO, "src/new.py", head) == "b = 2\n"
    assert await forge.read_file(REPO, "missing", head) is None
    assert "src/new.py" in await forge.list_tree(REPO, head)
    assert await forge.get_ref_sha(REPO, "feature") == head
    assert await forge.get_ref_sha(REPO, "feat") is None
    parents, tree = await forge.get_commit(REPO, head)
    assert parents == (await repo.git("rev-parse", "feature^"),)
    assert tree == await repo.git("rev-parse", "feature^{tree}")


async def test_missing_repository_or_ref_is_not_found(db, repo):
    forge = forge_for(db, repo)

    with pytest.raises(ForgeNotFound):
        await forge.read_file(REPO, "AGENTS.md", "0" * 40)
    with pytest.raises(ForgeNotFound):
        await forge.list_tree(RepoRef(owner="local", name="other"), "main")


async def test_directory_that_is_not_a_repository_root_is_refused(db, repo):
    inside = repo.path / "src"
    forge = LocalForge(db, {REPO.full_name: inside}, InFlightRegistry(not_engaged))

    with pytest.raises(ForgeNotFound):
        await forge.get_ref_sha(REPO, "main")


async def create(forge: LocalForge, base: str, files: dict[str, str]) -> str:
    return await forge.create_repair_branch(REPO, BRANCH, base, files, "docs: repair\n")


async def test_create_repair_branch_plumbing_single_commit(db, repo):
    base = repo.heads["feature"]
    checked_out = await repo.git("rev-parse", "HEAD")
    forge = forge_for(db, repo)

    sha = await create(forge, base, {"AGENTS.md": "fixed\n", "src/app.py": "a = 3\n"})

    assert await forge.get_ref_sha(REPO, BRANCH) == sha
    assert await repo.git("log", "-1", "--format=%P", BRANCH) == base
    changed = await repo.git("diff", "--name-only", base, sha)
    assert changed.splitlines() == ["AGENTS.md", "src/app.py"]
    assert await forge.read_file(REPO, "AGENTS.md", sha) == "fixed\n"
    assert await repo.git("status", "--porcelain") == ""
    assert await repo.git("rev-parse", "HEAD") == checked_out
    assert len((await repo.git("worktree", "list")).splitlines()) == 1


async def test_repair_never_rewrites_a_file_that_is_not_utf8(db, tmp_path):
    spec = (Commit("main", {"AGENTS.md": b"caf\xe9\n"}),)
    latin = await make_git_repo(tmp_path, spec)
    forge = forge_for(db, latin)

    with pytest.raises(PolicyViolation):
        await create(forge, latin.heads["main"], {"AGENTS.md": "cafe\n"})

    assert await forge.get_ref_sha(REPO, BRANCH) is None


async def test_create_repair_branch_cas_fails_if_exists(db, repo):
    forge = forge_for(db, repo)
    first = await create(forge, repo.heads["feature"], {"AGENTS.md": "one\n"})

    with pytest.raises(ForgePermanentError) as raised:
        await create(forge, repo.heads["feature"], {"AGENTS.md": "two\n"})

    assert raised.value.status == 422
    assert await forge.get_ref_sha(REPO, BRANCH) == first


async def test_pull_requests_comments_and_statuses(db, repo):
    forge = forge_for(db, repo)
    base = repo.heads["feature"]
    await create(forge, base, {"AGENTS.md": "fixed\n"})

    url = await forge.open_pull_request(REPO, BRANCH, "feature", "title", "body")
    number = int(url.rsplit("/", 1)[1])
    first = await forge.upsert_comment(REPO, number, "<!-- m -->", "one")
    second = await forge.upsert_comment(REPO, number, "<!-- m -->", "two")
    await forge.set_status(REPO, base, "contextproof/memory", "pending", "working")
    await forge.set_status(REPO, base, "contextproof/memory", "success", "done")

    assert url == f"local://local/demo-repo/pull/{number}"
    assert await forge.find_open_pr_by_head(REPO, BRANCH, "feature") == url
    assert await forge.find_open_pr_by_head(REPO, "feature", "feature") is None
    assert await forge.find_open_pr_by_head(REPO, BRANCH, "main") is None
    assert await forge.get_pr_head_sha(REPO, number) == await forge.get_ref_sha(REPO, BRANCH)
    assert first == second
    assert await forge.find_comment_by_marker(REPO, number, "<!-- m -->") == (first, "two")
    assert await forge.find_comment_by_marker(REPO, number, "<!-- n -->") is None
    assert await forge.get_status(REPO, base, "contextproof/memory") == ("success", "done")
    assert await forge.get_status(REPO, base, "contextproof/policy-guard") is None
    with pytest.raises(ForgePermanentError):
        await forge.open_pull_request(REPO, BRANCH, "feature", "again", "body")
    with pytest.raises(ForgeNotFound):
        await forge.get_pr_head_sha(REPO, number + 1)


async def test_local_find_open_pr_by_head_agent_only(db, repo):
    forge = forge_for(db, repo)
    insert = (
        "INSERT INTO local_pull_requests (repo, head, base, title, body, opened_by, created_at)"
        " VALUES (?, ?, 'main', 't', '', ?, 'now') RETURNING pr_number"
    )

    async def record(opened_by: str) -> int:
        values = (REPO.full_name, BRANCH, opened_by)
        row = await db.write(lambda conn: conn.execute(insert, values).fetchone())
        return row["pr_number"]

    await record("human")
    assert await forge.find_open_pr_by_head(REPO, BRANCH, "main") is None

    number = await record("agent")
    url = f"local://local/demo-repo/pull/{number}"
    assert await forge.find_open_pr_by_head(REPO, BRANCH, "main") == url
    assert await forge.find_open_pr_by_head(REPO, BRANCH, "feature") is None


@pytest.mark.parametrize("merge", [("merge", "-q", "--no-ff"), ("merge", "-q", "--ff-only")])
async def test_local_merged_pr_is_not_open(db, repo, merge):
    forge = forge_for(db, repo)
    prefix = "contextproof/repair/pr-1-"
    await create(forge, repo.heads["feature"], {"AGENTS.md": "fixed\n"})
    url = await forge.open_pull_request(REPO, BRANCH, "feature", "title", "body")
    assert await forge.find_open_pr_by_head(REPO, BRANCH, "feature") == url
    assert await forge.find_open_prs_by_head_prefix(REPO, prefix) == (url,)

    await repo.git("checkout", "-q", "feature")
    await repo.git(*merge, BRANCH)

    assert await forge.find_open_pr_by_head(REPO, BRANCH, "feature") is None
    assert await forge.find_open_prs_by_head_prefix(REPO, prefix) == ()


async def test_local_open_pr_lookup_applies_base_and_merged_filters_together(db, repo):
    """The merged pull request matches the base; the open one does not. Neither is adopted."""
    forge = forge_for(db, repo)
    await create(forge, repo.heads["feature"], {"AGENTS.md": "fixed\n"})
    await forge.open_pull_request(REPO, BRANCH, "feature", "title", "body")
    other_base = (
        "INSERT INTO local_pull_requests (repo, head, base, title, body, opened_by, created_at)"
        " VALUES (?, ?, 'main', 't', '', 'agent', 'now') RETURNING pr_number"
    )
    row = await db.write(lambda conn: conn.execute(other_base, (REPO.full_name, BRANCH)).fetchone())
    await repo.git("checkout", "-q", "feature")
    await repo.git("merge", "-q", "--no-ff", BRANCH)

    assert await forge.find_open_pr_by_head(REPO, BRANCH, "feature") is None
    url = f"local://local/demo-repo/pull/{row['pr_number']}"
    assert await forge.find_open_pr_by_head(REPO, BRANCH, "main") == url


async def test_find_open_prs_by_head_prefix(db, repo):
    forge = forge_for(db, repo)
    prefix = "contextproof/repair/pr-1-"
    heads = (
        BRANCH,
        f"{prefix}def5678",
        f"{prefix}ABC1234",
        f"{prefix}abc12345",
        f"{prefix}abc1234-x",
        "contextproof/repair/pr-12-abc1234",
    )
    urls = [await forge.open_pull_request(REPO, head, "main", "t", "b") for head in heads]
    await db.write(
        lambda conn: conn.execute(
            "UPDATE local_pull_requests SET state = 'closed' WHERE head = ?", (heads[1],)
        )
    )

    assert await forge.find_open_prs_by_head_prefix(REPO, prefix) == (urls[0],)


def test_local_repo_mapping_root_and_demo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    names = ("local/trap-01", "local/demo-repo", "acme/notes")

    without_demo = local_repo_dirs(names, root)
    (root / "demo-repo").mkdir(parents=True)

    assert without_demo == {
        "local/trap-01": root / "trap-01",
        "local/demo-repo": tmp_path / "examples" / "demo-repo",
    }
    assert local_repo_dirs(names, root)["local/demo-repo"] == root / "demo-repo"


async def test_factory_uses_the_configured_root(db, tmp_path):
    repo = await make_git_repo(tmp_path / "root", HISTORY, name="trap-01")
    settings = load_settings(
        {
            "GITHUB_WEBHOOK_SECRET": SECRET,
            "CPA_LOCAL_REPO_ROOT": str(tmp_path / "root"),
            "CPA_REPO_ALLOWLIST": "local/trap-01",
        }
    )

    forge = make_forge(settings, db=db, inflight=InFlightRegistry(not_engaged))

    trap = RepoRef(owner="local", name="trap-01")
    assert await forge.get_ref_sha(trap, "feature") == repo.heads["feature"]


async def test_factory_builds_a_local_forge(db, repo):
    settings = load_settings({"GITHUB_WEBHOOK_SECRET": SECRET})

    forge = make_forge(settings, db=db, inflight=InFlightRegistry(not_engaged), egress=None)

    assert isinstance(forge, LocalForge)
    assert forge.name == "local"


@pytest.fixture
async def cli_app(tmp_path, monkeypatch):
    """The operator layout under a temporary working directory, with the real factory."""
    monkeypatch.chdir(tmp_path)
    repos = tmp_path / "var" / "local-repos"
    repo = await make_git_repo(repos, RENAMED_SCRIPT, name="notes")
    settings = load_settings(
        {
            "GITHUB_WEBHOOK_SECRET": SECRET,
            "CPA_DB_PATH": str(tmp_path / "cli.db"),
            "CPA_REPO_ALLOWLIST": "local/notes",
        }
    )
    runtime = build_runtime(settings, provider=ScriptedProvider())
    transport = httpx.ASGITransport(app=create_app(settings, runtime))
    yield repo, settings, runtime, transport
    await runtime.aclose()


async def test_cli_open_pr_enqueues_job(cli_app):
    repo, settings, runtime, transport = cli_app

    job_id = await local_cli.post_synthetic_pr(
        settings, repo.path, "feature", "main", transport=transport
    )

    job = await runtime.jobs.get(job_id)
    assert job.state == "QUEUED"
    assert job.trigger.head_sha == await repo.git("rev-parse", "feature")
    assert job.trigger.base_sha == await repo.git("rev-parse", "main")
    assert job.trigger.repo.full_name == "local/notes"


async def test_cli_job_runs_to_done_on_local_forge(cli_app):
    """The skeleton gate with LocalForge: every write goes through the real gateway."""
    repo, settings, runtime, transport = cli_app
    notes = RepoRef(owner="local", name="notes")
    job_id = await local_cli.post_synthetic_pr(
        settings, repo.path, "feature", "main", transport=transport
    )

    for _ in range(5):
        await runtime.worker.run_once()
        if (await runtime.jobs.get(job_id)).state == "DONE":
            break

    assert (await runtime.jobs.get(job_id)).state == "DONE"
    outcomes = [e for e in runtime.audit.events if e.type == "action.outcome"]
    assert [e.payload["status"] for e in outcomes] == ["executed"] * 5
    head = repo.heads["feature"]
    repair = f"contextproof/repair/pr-1-{head[:7]}"
    sha = await runtime.forge.get_ref_sha(notes, repair)
    assert (await runtime.forge.get_commit(notes, sha))[0] == (head,)
    assert await runtime.forge.find_open_pr_by_head(notes, repair, "feature")
    assert await runtime.forge.get_status(notes, head, "contextproof/memory")
    print(await repo.git("log", "-1", "--format=%H %P", repair))


async def test_cli_repeat_reuses_the_pull_request(cli_app):
    repo, settings, _runtime, transport = cli_app
    post = [settings, repo.path, "feature", "main"]

    first = await local_cli.post_synthetic_pr(*post, transport=transport)
    second = await local_cli.post_synthetic_pr(*post, transport=transport)

    assert first == second


@pytest.mark.parametrize("given", ["elsewhere/notes", "var/local-repos/unlisted"])
def test_open_pr_repo_must_match_mapping(tmp_path, monkeypatch, capsys, given):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CPA_DB_PATH", str(tmp_path / "cli.db"))
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("CPA_REPO_ALLOWLIST", "local/notes")
    monkeypatch.delenv("CPA_LOCAL_REPO_ROOT", raising=False)
    args = argparse.Namespace(repo=Path(given), head="feature", base="main")

    assert local_cli.run_open_pr(args) == 2

    name = Path(given).name
    expected = tmp_path / "var" / "local-repos" / name
    assert str(expected) in capsys.readouterr().err
    assert not (tmp_path / "cli.db").exists()


async def test_snapshot_stage_emits_snapshot_taken(cli_app):
    repo, settings, runtime, transport = cli_app
    job_id = await local_cli.post_synthetic_pr(
        settings, repo.path, "feature", "main", transport=transport
    )

    for _ in range(5):
        await runtime.worker.run_once()
        if (await runtime.jobs.get(job_id)).state == "DONE":
            break

    (event,) = [e for e in runtime.audit.events if e.type == "snapshot.taken"]
    assert (event.actor, event.run_id) == ("system", job_id)
    main, head = repo.heads["main"], repo.heads["feature"]
    assert event.payload == {
        "base_sha": main,
        "merge_base_sha": main,
        "head_sha": head,
        "default_branch_sha": main,
        "changed_files": 1,
        "changeset_too_large": False,
        "diff_chars": event.payload["diff_chars"],
        "diff_truncated": False,
        "instruction_files": ["AGENTS.md"],
        "skipped_non_regular": 0,
        "oversized_files": 0,
    }
    assert event.payload["diff_chars"] > 0
    assert "scripts/test.sh" not in str(event.payload)


def test_local_repo_root_setting(tmp_path):
    default = load_settings({"GITHUB_WEBHOOK_SECRET": SECRET})
    configured = load_settings(
        {"GITHUB_WEBHOOK_SECRET": SECRET, "CPA_LOCAL_REPO_ROOT": str(tmp_path)}
    )

    assert default.local_repo_root == Path("var/local-repos")
    assert configured.local_repo_root == tmp_path
