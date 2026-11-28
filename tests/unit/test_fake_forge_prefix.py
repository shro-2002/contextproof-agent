"""API 2.1: only same-repository heads with the exact repair-branch shape count."""

import pytest

from tests.helpers.builders import REPO, make_snapshot
from tests.helpers.fake_forge import FakeForge

PREFIX = "contextproof/repair/pr-7-"
OURS = f"{PREFIX}abc1234"


def forge_with(head, repo=None):
    forge = FakeForge(make_snapshot())
    forge.prs[head] = "url"
    if repo:
        forge.pr_head_repos[head] = repo
    return forge


async def found(forge):
    return await forge.find_open_prs_by_head_prefix(REPO, PREFIX)


async def test_own_repair_pr_found():
    assert await found(forge_with(OURS)) == ("url",)


async def test_fork_head_ignored():
    assert await found(forge_with(OURS, "attacker/demo-repo")) == ()


@pytest.mark.parametrize(
    "head", [f"{PREFIX}ABC1234", f"{PREFIX}abc12345", f"{PREFIX}abc1234-x", f"{PREFIX}evil"]
)
async def test_lookalike_head_ignored(head):
    assert await found(forge_with(head)) == ()


async def test_other_pull_request_number_ignored():
    assert await found(forge_with("contextproof/repair/pr-70-abc1234")) == ()
