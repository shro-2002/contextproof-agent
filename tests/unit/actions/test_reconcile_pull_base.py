"""Reconciliation adopts a pull request only when it targets the planned base (ruling
2026-11-29)."""

import inspect

import pytest

from contextproof_agent.forge.base import ForgePort
from contextproof_agent.forge.github import GitHubForge
from contextproof_agent.forge.local import LocalForge
from tests.helpers.fake_forge import FakeForge
from tests.unit.actions.test_gateway import planned, pull_proposal, rig
from tests.unit.actions.test_reconcile import crash, ready, sends


async def test_reconcile_does_not_adopt_a_pull_request_into_another_base(tmp_path):
    async with rig(tmp_path) as r:
        await ready(r, pull_proposal)
        await crash(r, pull_proposal(), applied=True)
        r.forge.pr_bases[planned(r.trigger)] = "another-branch"
        before = len(r.events())
        outcome = await r.execute(pull_proposal())

    assert outcome.status == "executed"
    assert sends(r, pull_proposal()) == 2, "the other pull request is not ours: open again"
    assert [(e["status"], e["detail"]) for e in r.events()[before:]] == [
        ("failed", "RECONCILED_NO_EFFECT"),
        ("executed", ""),
    ]


@pytest.mark.parametrize("forge", [ForgePort, LocalForge, GitHubForge, FakeForge])
def test_planned_base_is_required(forge):
    """No adapter may default it to "any base"."""
    base = inspect.signature(forge.find_open_pr_by_head).parameters["base"]
    assert base.default is inspect.Parameter.empty
