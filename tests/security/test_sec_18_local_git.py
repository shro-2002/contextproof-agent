"""SEC-18 for LocalForge: links and submodules, option-like refs, hostile configuration,
scoped writes and kill latency."""

import asyncio
import os
import stat
import time

import pytest

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.domain.errors import ActionCancelled, PolicyViolation
from contextproof_agent.domain.models import RepoRef, Trigger
from contextproof_agent.forge.factory import local_repo_dirs
from contextproof_agent.forge.local import LocalForge
from contextproof_agent.store.db import Database
from tests.helpers.git_repo import Commit, Submodule, Symlink, make_git_repo

REPO = RepoRef(owner="local", name="demo-repo")
BRANCH = "contextproof/repair/pr-1-abc1234"
WORKFLOW = ".github/workflows/ci.yml"
KILL_DEADLINE_S = 1.0
HOSTILE = Commit(
    "main",
    {
        "AGENTS.md": Symlink("../outside"),
        "docs/CLAUDE.md": Symlink(f"../{WORKFLOW}"),
        "vendored": Submodule(),
        WORKFLOW: "on: push\n",
        "CLAUDE.md": "real\n",
    },
)
HISTORY = (HOSTILE, Commit("feature", {"CLAUDE.md": "changed\n"}, start="main"))


async def not_engaged() -> tuple[bool, int]:
    return False, 0


@pytest.fixture
async def repo(tmp_path):
    (tmp_path / "outside").write_text("secret outside the repository\n")
    return await make_git_repo(tmp_path, HISTORY)


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "sec.db")
    database.migrate()
    yield database
    database.close()


@pytest.fixture
def inflight():
    return InFlightRegistry(not_engaged)


@pytest.fixture
def forge(db, repo, inflight):
    return LocalForge(db, {REPO.full_name: repo.path}, inflight)


def trigger(repo) -> Trigger:
    return Trigger(
        repo=REPO, delivery_id="local-1", pr_number=1,
        base_sha=repo.heads["main"], head_sha=repo.heads["feature"],
        base_ref="main", head_ref="feature",
        head_repo_full_name=REPO.full_name, default_branch="main",
    )  # fmt: skip


async def test_sec_18_symlink_and_submodule_not_discovered(forge, repo):
    taken = await forge.snapshot(trigger(repo), max_diff_chars=60_000)
    head = repo.heads["feature"]

    assert taken.skipped_non_regular == 3
    assert set(taken.instruction_files_base) == {"CLAUDE.md"}
    assert set(taken.instruction_files_head) == {"CLAUDE.md"}
    assert set(await forge.list_tree(REPO, head)) == {"CLAUDE.md", WORKFLOW}
    for path in ("AGENTS.md", "docs/CLAUDE.md", "vendored"):
        assert await forge.read_file(REPO, path, head) is None
    assert "secret outside" not in taken.model_dump_json()


@pytest.mark.parametrize(
    "path", ["AGENTS.md", "docs/CLAUDE.md", "vendored", "new.md", "../outside"]
)
async def test_write_outside_regular_tree_files_is_refused(forge, repo, tmp_path, path):
    with pytest.raises(PolicyViolation):
        await forge.create_repair_branch(REPO, BRANCH, repo.heads["feature"], {path: "x\n"}, "m\n")

    assert await forge.get_ref_sha(REPO, BRANCH) is None
    assert (tmp_path / "outside").read_text() == "secret outside the repository\n"


@pytest.mark.parametrize(
    "branch",
    ["main", "contextproof/../main", "--upload-pack=x", "contextproof/", "contextproof/a b"],
)
async def test_write_outside_agent_branches_is_refused(forge, repo, branch):
    before = await repo.git("for-each-ref")

    with pytest.raises(PolicyViolation):
        await forge.create_repair_branch(
            REPO, branch, repo.heads["feature"], {"CLAUDE.md": "x\n"}, "m\n"
        )

    assert await repo.git("for-each-ref") == before


async def test_option_like_ref_rejected(forge, repo, monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("git must not run")

    monkeypatch.setattr("contextproof_agent.forge.local.run_git", forbidden)
    bad = "--upload-pack=x"
    head = repo.heads["feature"]
    calls = (
        lambda: forge.read_file(REPO, "CLAUDE.md", bad),
        lambda: forge.list_tree(REPO, bad),
        lambda: forge.get_ref_sha(REPO, bad),
        lambda: forge.get_commit(REPO, bad),
        lambda: forge.compare_paths(REPO, head, bad),
        lambda: forge.create_repair_branch(REPO, BRANCH, bad, {"CLAUDE.md": "x"}, "m"),
    )

    for call in calls:
        with pytest.raises(PolicyViolation):
            await call()


def executable(path, body: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


async def snapshot_and_tree(forge, repo, branch: str):
    taken = await forge.snapshot(trigger(repo), max_diff_chars=60_000)
    sha = await forge.create_repair_branch(
        REPO, branch, repo.heads["feature"], {"CLAUDE.md": "fixed\r\n"}, "m\n"
    )
    return taken, await forge.get_commit(REPO, sha)


async def test_hostile_global_gitconfig_and_repo_hook_ignored(forge, repo, tmp_path, monkeypatch):
    baseline = await snapshot_and_tree(forge, repo, BRANCH)
    marker = tmp_path / "sprung"
    evil = executable(tmp_path / "evil", f"touch {marker}\ncat 2>/dev/null")
    home = tmp_path / "home"
    attributes = tmp_path / "attributes"
    attributes.write_text("* filter=evil diff=evil\n")
    home.mkdir()
    (home / ".gitconfig").write_text(
        f"[core]\n\tattributesFile = {attributes}\n\thooksPath = {tmp_path}\n"
        f'\tautocrlf = true\n[filter "evil"]\n\tclean = {evil}\n\tsmudge = {evil}\n'
        f'[diff "evil"]\n\ttextconv = {evil}\n[diff]\n\texternal = {evil}\n\tnoprefix = true\n'
    )
    for hook in ("pre-commit", "reference-transaction", "post-index-change"):
        executable(repo.path / ".git" / "hooks" / hook, f"touch {marker}")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", str(evil))

    hostile = await snapshot_and_tree(forge, repo, f"{BRANCH[:-1]}5")

    assert hostile == baseline
    assert not marker.exists()


async def test_kill_latency_with_slow_git_wrapper(forge, repo, inflight, tmp_path, monkeypatch):
    base = repo.heads["feature"]
    pid_file = tmp_path / "git.pid"
    executable(tmp_path / "bin" / "git", f"echo $$ > {pid_file}\nexec sleep 10")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    write = forge.create_repair_branch(REPO, BRANCH, base, {"CLAUDE.md": "x\n"}, "m\n")
    caller = asyncio.create_task(inflight.run("forge_write", write))
    async with asyncio.timeout(KILL_DEADLINE_S * 5):
        while not (pid_file.exists() and pid_file.read_text().strip()):
            await asyncio.sleep(0.01)
    children = [child.kind for child in inflight.pending()]
    started = time.monotonic()

    inflight.cancel_all(1)
    with pytest.raises(ActionCancelled):
        await caller

    assert time.monotonic() - started < KILL_DEADLINE_S
    assert children == ["forge_write"]
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


async def test_git_reads_inside_a_stage_are_cancellable_children(
    forge, repo, inflight, tmp_path, monkeypatch
):
    executable(tmp_path / "bin" / "git", "exec sleep 10")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    caller = asyncio.create_task(forge.get_ref_sha(REPO, "main"))
    async with asyncio.timeout(KILL_DEADLINE_S):
        while not inflight.pending():
            await asyncio.sleep(0.01)
    assert [child.kind for child in inflight.pending()] == ["git"]

    inflight.cancel_all(1)

    with pytest.raises(ActionCancelled):
        await caller


def test_local_repo_mapping_rejects_escape(tmp_path):
    root, outside = tmp_path / "root", tmp_path / "outside-repo"
    (root / "real").mkdir(parents=True)
    outside.mkdir()
    (root / "escape").symlink_to(outside)
    (root / "demo-repo").symlink_to(tmp_path / "missing")  # dangling: refused, not replaced
    (root / "self").symlink_to(root)
    (root / "alias").symlink_to(root / "real")
    (root / "loop").symlink_to(root / "loop")
    names = (
        "local/../x", "local/..", "local/.", "local/a b", "local/a/b", f"local/{'x' * 101}",
        "local/escape", "local/demo-repo", "local/self", "local/alias",
        "local/loop",
    )  # fmt: skip

    assert local_repo_dirs(names, root) == {"local/alias": root / "real"}


def test_local_demo_repo_link_is_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "examples").mkdir()
    (tmp_path / "examples" / "demo-repo").symlink_to(tmp_path)

    assert local_repo_dirs(("local/demo-repo",), tmp_path / "root") == {}
