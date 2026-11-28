"""SEC-18: hostile git configuration and environment cannot run code or change output.

Each test plants one hostile setting and fails if the matching protection in
`gitutil.py` is removed. Repository-local clean/smudge filters are not covered: a
repository supplied by someone else must be treated as code (LLD section 15).
"""

import stat

import pytest

from contextproof_agent.domain.errors import ForgePermanentError
from contextproof_agent.gitutil import DIFF_FLAGS, run_git


class Trap:
    """A directory of hostile scripts; `sprung()` is true once any of them ran."""

    def __init__(self, root):
        self.root = root
        self.marker = root / "sprung"
        self.script = self.executable(root / "evil")

    def executable(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\ntouch {self.marker}\ncat 2>/dev/null\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path

    def filter_config(self, path):
        """A config file that runs the script on every `git add`."""
        attributes = self.root / "attributes"
        attributes.write_text("* filter=evil\n")
        path.write_text(
            f'[core]\n\tattributesFile = {attributes}\n[filter "evil"]\n'
            f"\tclean = {self.script}\n[user]\n\tnickname = injected\n"
        )
        return path

    def sprung(self):
        return self.marker.exists()


@pytest.fixture
def trap(tmp_path):
    root = tmp_path / "trap"
    root.mkdir()
    return Trap(root)


@pytest.fixture
async def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    await run_git(["init", "-q", "-b", "main"], repo_dir=path)
    await commit(path, "one\n")
    return path


async def commit(repo, content, name="a.txt", **kwargs):
    (repo / name).write_text(content)
    await run_git(["add", name], repo_dir=repo, **kwargs)
    await run_git(["commit", "-q", "-m", "c"], repo_dir=repo, **kwargs)


async def local_config(repo, key, value):
    await run_git(["config", "--local", key, str(value)], repo_dir=repo)


async def assert_not_injected(repo, extra_env):
    with pytest.raises(ForgePermanentError):
        await run_git(["config", "--get", "user.nickname"], repo_dir=repo, extra_env=extra_env)


async def test_sec_18_global_config_ignored_even_with_home(repo, trap):
    trap.filter_config(trap.root / ".gitconfig")
    hostile = {"HOME": str(trap.root), "XDG_CONFIG_HOME": str(trap.root)}
    await commit(repo, "two\n", extra_env=hostile)
    await assert_not_injected(repo, hostile)
    assert not trap.sprung()


async def test_sec_18_caller_cannot_point_at_another_global_config(repo, trap):
    path = trap.filter_config(trap.root / "global.cfg")
    hostile = {"GIT_CONFIG_GLOBAL": str(path)}
    await commit(repo, "two\n", extra_env=hostile)
    await assert_not_injected(repo, hostile)
    assert not trap.sprung()


async def test_sec_18_system_config_ignored(repo, trap):
    path = trap.filter_config(trap.root / "system.cfg")
    hostile = {"GIT_CONFIG_SYSTEM": str(path), "GIT_CONFIG_NOSYSTEM": "0"}
    await commit(repo, "two\n", extra_env=hostile)
    await assert_not_injected(repo, hostile)
    assert not trap.sprung()


async def test_sec_18_process_environment_not_inherited(repo, trap, monkeypatch):
    (repo / "a.txt").write_text("changed\n")
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", str(trap.script))
    monkeypatch.setenv("GIT_DIR", str(trap.root / "elsewhere"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.nickname")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "injected")
    assert b"+changed" in await run_git(["diff"], repo_dir=repo)
    await assert_not_injected(repo, None)
    assert not trap.sprung()


async def test_sec_18_repository_hooks_do_not_run(repo, trap):
    for hook in ("pre-commit", "post-commit", "reference-transaction"):
        trap.executable(repo / ".git" / "hooks" / hook)
    await commit(repo, "two\n")
    await run_git(["update-ref", "refs/heads/other", "HEAD"], repo_dir=repo)
    assert not trap.sprung()


async def test_sec_18_repository_signing_does_not_run(repo, trap):
    await local_config(repo, "commit.gpgsign", "true")
    await local_config(repo, "gpg.program", trap.script)
    await commit(repo, "two\n")
    assert not trap.sprung()


async def test_sec_18_repository_fsmonitor_does_not_run(repo, trap):
    await local_config(repo, "core.fsmonitor", trap.script)
    await run_git(["status", "--porcelain"], repo_dir=repo)
    assert not trap.sprung()


async def test_sec_18_paths_are_not_quoted(repo):
    await local_config(repo, "core.quotePath", "true")
    await commit(repo, "x\n", name="café.txt")
    assert "café.txt".encode() in await run_git(["ls-files"], repo_dir=repo)


@pytest.mark.parametrize(
    "setting",
    ["diff.external", "diff.evil.textconv", "diff.noprefix", "color.diff"],
)
async def test_sec_18_diff_flags_defeat_repository_diff_settings(repo, trap, setting):
    values = {"diff.noprefix": "true", "color.diff": "always"}
    await commit(repo, "two\n")
    (repo / ".git" / "info" / "attributes").write_text("*.txt diff=evil\n")
    await local_config(repo, setting, values.get(setting, trap.script))
    output = await run_git(["diff", *DIFF_FLAGS, "HEAD~1", "HEAD"], repo_dir=repo)

    assert b"--- a/a.txt" in output and b"+two" in output
    assert b"\x1b[" not in output
    assert not trap.sprung()


async def test_sec_18_credential_prompt_disabled(repo):
    request = b"protocol=https\nhost=example.invalid\n\n"
    with pytest.raises(ForgePermanentError, match="terminal prompts disabled"):
        await run_git(
            ["credential", "fill"],
            repo_dir=repo,
            input=request,
            extra_env={"GIT_TERMINAL_PROMPT": "1"},
        )
