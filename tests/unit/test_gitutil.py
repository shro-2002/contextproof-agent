import asyncio
import os
import stat
import time

import pytest

from contextproof_agent.domain.errors import ForgePermanentError, PolicyViolation
from contextproof_agent.gitutil import DIFF_FLAGS, ensure_safe_ref, run_git

FIXED_DATES = {
    "GIT_AUTHOR_DATE": "2026-11-28T09:00:00Z",
    "GIT_COMMITTER_DATE": "2026-11-28T09:00:00Z",
}
KILL_DEADLINE_S = 1.0
START_DEADLINE_S = 5.0


def write_script(path, body):
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


async def scripted_repo(repo, marker):
    # HOME is handed to git so that only the isolation settings keep its config out.
    env = FIXED_DATES | {"HOME": os.environ["HOME"]}
    repo.mkdir()
    await run_git(["init", "-q", "-b", "main"], repo_dir=repo)
    write_script(repo / ".git" / "hooks" / "pre-commit", f"touch {marker}")
    outputs = []
    for content in ("one\n", "two\n"):
        (repo / "a.txt").write_text(content)
        await run_git(["add", "a.txt"], repo_dir=repo, extra_env=env)
        await run_git(["commit", "-q", "-m", content], repo_dir=repo, extra_env=env)
    outputs.append(await run_git(["diff", *DIFF_FLAGS, "HEAD~1", "HEAD"], repo_dir=repo))
    tree = (await run_git(["write-tree"], repo_dir=repo)).strip().decode()
    outputs.append(
        await run_git(
            ["commit-tree", tree, "-p", "HEAD", "-F", "-"],
            repo_dir=repo,
            input=b"plumbing\n",
            extra_env=env,
        )
    )
    return outputs


async def test_run_git_isolated_env(tmp_path, monkeypatch):
    clean_home, hostile_home = tmp_path / "clean", tmp_path / "hostile"
    clean_home.mkdir()
    (hostile_home / "hooks").mkdir(parents=True)
    marker = tmp_path / "hook-ran"
    write_script(hostile_home / "hooks" / "pre-commit", f"touch {marker}")
    write_script(hostile_home / "external", f"touch {marker}; echo hijacked")
    (hostile_home / "attributes").write_text("* filter=evil\n")
    (hostile_home / ".gitconfig").write_text(
        f"[core]\n\tpager = {hostile_home}/external\n\thooksPath = {hostile_home}/hooks\n"
        f"\tattributesFile = {hostile_home}/attributes\n"
        f'[filter "evil"]\n\tclean = {hostile_home}/external\n'
        f"[diff]\n\texternal = {hostile_home}/external\n[commit]\n\tgpgsign = true\n"
    )
    monkeypatch.setenv("HOME", str(clean_home))
    baseline = await scripted_repo(tmp_path / "baseline", marker)
    monkeypatch.setenv("HOME", str(hostile_home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(hostile_home / ".gitconfig"))
    hostile = await scripted_repo(tmp_path / "attacked", marker)

    assert hostile == baseline
    assert b"+two" in hostile[0]
    assert not marker.exists()


async def test_extra_env_cannot_undo_isolation(tmp_path):
    await run_git(["init", "-q"], repo_dir=tmp_path)
    config = tmp_path / "evil.gitconfig"
    config.write_text("[user]\n\tnickname = injected\n")
    with pytest.raises(ForgePermanentError):
        await run_git(
            ["config", "--get", "user.nickname"],
            repo_dir=tmp_path,
            extra_env={"GIT_CONFIG_GLOBAL": str(config)},
        )


def process_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.fixture
def sleeping_git(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    pid_file = tmp_path / "pids"
    write_script(
        bin_dir / "git",
        f'sleep 10 &\necho "$$ $!" > {pid_file}.tmp\nmv {pid_file}.tmp {pid_file}\nwait',
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return pid_file


async def started_pids(pid_file):
    deadline = time.monotonic() + START_DEADLINE_S
    while not pid_file.exists():
        assert time.monotonic() < deadline, "fake git never started"
        await asyncio.sleep(0.01)
    return [int(pid) for pid in pid_file.read_text().split()]


async def test_run_git_cancel_kills_child(tmp_path, sleeping_git):
    task = asyncio.create_task(run_git(["status"], repo_dir=tmp_path))
    pids = await started_pids(sleeping_git)
    started = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert time.monotonic() - started < KILL_DEADLINE_S
    assert not process_alive(pids[0]), "child not reaped"


async def test_run_git_timeout_kills_child(tmp_path, sleeping_git):
    with pytest.raises(TimeoutError):
        await run_git(["status"], repo_dir=tmp_path, timeout_s=START_DEADLINE_S / 2)
    pids = [int(pid) for pid in sleeping_git.read_text().split()]
    assert not process_alive(pids[0])


@pytest.mark.parametrize("ref", ["-x", "--upload-pack=/bin/sh", ""])
def test_option_like_ref_rejected(ref):
    with pytest.raises(PolicyViolation):
        ensure_safe_ref(ref)


async def test_leading_global_option_rejected(tmp_path):
    with pytest.raises(PolicyViolation):
        await run_git(["-c", "core.pager=x", "log"], repo_dir=tmp_path)


async def test_failed_git_raises_typed_error(tmp_path):
    with pytest.raises(ForgePermanentError) as caught:
        await run_git(["rev-parse", "HEAD"], repo_dir=tmp_path)
    assert caught.value.status != 0
