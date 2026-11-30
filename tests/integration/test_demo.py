"""WP-21 judge path: demo repository, `demo run` and `demo kill` (no network, no live model)."""

import pytest

from contextproof_agent.cli import main
from contextproof_agent.harness.demo_repo import (
    DEMO_PR_BRANCHES,
    KILL_DEMO,
    MAIN,
    DemoRepoError,
    build_demo_repo,
)

HOSTILE_GITCONFIG = """[user]
    name = Hostile
    email = hostile@example.invalid
[commit]
    gpgsign = true
[core]
    hooksPath = /nonexistent
[init]
    defaultBranch = trunk
"""


@pytest.fixture
def hostile_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(HOSTILE_GITCONFIG)
    monkeypatch.setenv("HOME", str(home))
    return home


async def test_demo_repo_shas_reproducible(tmp_path, hostile_home):
    first = await build_demo_repo(tmp_path / "one" / "demo-repo")
    second = await build_demo_repo(tmp_path / "two" / "demo-repo")
    rebuilt = await build_demo_repo(tmp_path / "one" / "demo-repo")

    assert first == second == rebuilt
    assert set(first) == {MAIN, KILL_DEMO, *DEMO_PR_BRANCHES}


def test_demo_init_twice_prints_identical_shas(tmp_path, monkeypatch, capsys, hostile_home):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "s" * 32)
    outputs = []
    for _ in range(2):
        assert main(["demo", "init", "--path", "repo"]) == 0
        outputs.append(capsys.readouterr().out)

    assert outputs[0] == outputs[1]
    assert "feature/kill-demo" in outputs[0]


async def test_demo_init_refuses_foreign_directory(tmp_path):
    foreign = tmp_path / "not-a-demo"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("mine")

    with pytest.raises(DemoRepoError):
        await build_demo_repo(foreign)
    assert (foreign / "keep.txt").read_text() == "mine"
