"""WP-10 reconciliation: truthful cancel outcomes and reconcile-before-retake (ADR-023)."""

import asyncio

import pytest

from contextproof_agent.domain.errors import (
    BranchTampered,
    ForgeRetryableError,
    KillSwitchEngaged,
    PolicyViolation,
    ShutdownCancelled,
)
from contextproof_agent.domain.models import ChangedFile
from contextproof_agent.pipeline import act
from tests.unit.actions.test_gateway import (
    AGENTS,
    ALL_ACTIONS,
    DEADLINE_S,
    REPAIRED,
    Rig,
    acting_context,
    branch_proposal,
    comment_proposal,
    planned,
    pull_proposal,
    repair_plan,
    rig,
    status_proposal,
)

LARGE_BODY_CHARS = 70_000
SHORT_TIMEOUT_S = 0.05
READS = ("get_ref_sha", "find_open_pr_by_head", "find_comment_by_marker", "get_status")


class Gate(asyncio.Event):
    """A forge gate that also reports when somebody is blocked on it."""

    def __init__(self) -> None:
        super().__init__()
        self.reached = asyncio.Event()

    async def wait(self) -> bool:
        self.reached.set()
        return await super().wait()


async def ready(r: Rig, build) -> None:
    """A pull request can only be opened on a branch this run created."""
    if build is pull_proposal:
        await r.execute(branch_proposal())


async def in_flight(r: Rig, proposal, *, applied: bool) -> asyncio.Task:
    """Start an action and stop it inside the forge call, before or after the write lands."""
    gates = r.forge.after_send if applied else r.forge.before_send
    gate = gates[proposal.action_type.value] = Gate()
    call = asyncio.create_task(r.execute(proposal))
    await asyncio.wait_for(gate.reached.wait(), DEADLINE_S)
    return call


async def crash(r: Rig, proposal, *, applied: bool) -> None:
    """Leave the row `attempted` with `sent=1`, as a process death would."""
    call = await in_flight(r, proposal, applied=applied)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    r.forge.before_send.clear()
    r.forge.after_send.clear()
    row = await r.row(proposal)
    assert (row.status, row.sent) == ("attempted", True)


def break_reads(r: Rig) -> None:
    async def fail(*args):
        raise ForgeRetryableError("down", status=503)

    for name in READS:
        setattr(r.forge, name, fail)


def heal_reads(r: Rig) -> None:
    for name in READS:
        delattr(r.forge, name)


def sends(r: Rig, proposal) -> int:
    return r.written().count(proposal.action_type.value)


@pytest.mark.parametrize("build", ALL_ACTIONS)
async def test_cancel_after_send_reconciled_executed_before_cancel(tmp_path, build):
    async with rig(tmp_path) as r:
        await ready(r, build)
        call = await in_flight(r, build(), applied=True)
        await r.runtime.killswitch.engage("stop", "operator")
        with pytest.raises(KillSwitchEngaged):
            await asyncio.wait_for(call, DEADLINE_S)
        row = await r.row(build())

    outcome = r.events()[-1]
    assert (row.status, row.sent) == ("executed_before_cancel", True)
    assert outcome["status"] == "executed_before_cancel"
    refs = {
        branch_proposal: r.forge.refs.get(planned(r.trigger)),
        pull_proposal: r.forge.prs.get(planned(r.trigger)),
        comment_proposal: "comment-1",
        status_proposal: None,
    }
    assert outcome["forge_ref"] == refs[build]
    assert (refs[build] or "contextproof/memory") in outcome["detail"], "the object is named"
    assert [e["status"] for e in r.events()].count("executed_before_cancel") == 1


@pytest.mark.parametrize("build", ALL_ACTIONS)
async def test_cancel_after_send_without_effect(tmp_path, build):
    async with rig(tmp_path) as r:
        await ready(r, build)
        call = await in_flight(r, build(), applied=False)
        await r.runtime.killswitch.engage("stop", "operator")
        with pytest.raises(KillSwitchEngaged):
            await asyncio.wait_for(call, DEADLINE_S)
        row = await r.row(build())

    assert (row.status, row.sent) == ("cancelled_before_effect", True)
    assert r.events()[-1]["status"] == "cancelled_before_effect"


async def test_shutdown_after_send_reconciles_and_reraises(tmp_path):
    async with rig(tmp_path) as r:
        call = await in_flight(r, status_proposal(), applied=True)
        r.runtime.inflight.cancel_all_for_shutdown()
        with pytest.raises(ShutdownCancelled):
            await asyncio.wait_for(call, DEADLINE_S)

    assert r.statuses() == ["executed_before_cancel"]


async def test_reconcile_read_failure_unknown(tmp_path):
    async with rig(tmp_path) as r:
        call = await in_flight(r, status_proposal(), applied=True)
        break_reads(r)
        await r.runtime.killswitch.engage("stop", "operator")
        with pytest.raises(KillSwitchEngaged):
            await asyncio.wait_for(call, DEADLINE_S)
        unknown = await r.row(status_proposal())
        heal_reads(r)
        # On restart (WP-11) the same read runs again, still while engaged.
        restarted = await r.runtime.gateway.reconcile(unknown.idempotency_key)

    assert unknown.status == "cancel_outcome_unknown"
    assert restarted.status == "executed_before_cancel"
    assert r.statuses() == ["cancel_outcome_unknown", "executed_before_cancel"]
    assert sends(r, status_proposal()) == 1


@pytest.mark.parametrize("build", ALL_ACTIONS)
async def test_sent_attempted_row_reconciled_before_retake(tmp_path, build):
    async with rig(tmp_path) as r:
        await ready(r, build)
        await crash(r, build(), applied=True)
        before = len(r.events())
        outcome = await r.execute(build())

    assert outcome.status == "executed"
    assert sends(r, build()) == 1, "an effect already present is never sent again"
    assert [e["status"] for e in r.events()[before:]] == ["executed"]


@pytest.mark.parametrize("build", ALL_ACTIONS)
async def test_sent_row_without_effect_closed_then_executed_once(tmp_path, build):
    async with rig(tmp_path) as r:
        await ready(r, build)
        await crash(r, build(), applied=False)
        before = len(r.events())
        outcome = await r.execute(build())
        row = await r.row(build())

    assert (outcome.status, row.status, row.sent) == ("executed", "executed", True)
    assert [(e["status"], e["detail"]) for e in r.events()[before:]] == [
        ("failed", "RECONCILED_NO_EFFECT"),
        ("executed", ""),
    ]
    assert sends(r, build()) == 1  # the crashed send never reached the forge


async def test_unfinished_refusal_row_does_not_block_a_later_try(tmp_path):
    """A crash between the two writes of a refusal leaves `attempted`, unsent, no params."""
    async with rig(tmp_path) as r:
        action = status_proposal()
        await r.runtime.actions.mark_attempted(
            action.idempotency_key, job_id=r.run_id, action_type=action.action_type, params={}
        )
        outcome = await r.execute(action)

    assert outcome.status == "executed"
    assert r.statuses() == ["failed", "executed"]


async def test_sent_row_read_failure_makes_no_call(tmp_path):
    async with rig(tmp_path) as r:
        await crash(r, status_proposal(), applied=False)
        break_reads(r)
        outcome = await r.execute(status_proposal())
        row = await r.row(status_proposal())

    assert outcome.status == row.status == "cancel_outcome_unknown"
    assert row.sent
    assert r.forge.writes == []


@pytest.mark.parametrize("applied", [True, False])
async def test_failed_sent_row_reconcile_first(tmp_path, applied):
    async with rig(tmp_path) as r:
        real = r.forge.set_status

        async def timeout_after_dispatch(*args) -> None:
            if applied:
                await real(*args)
            raise ForgeRetryableError("timeout")

        r.forge.set_status = timeout_after_dispatch
        with pytest.raises(ForgeRetryableError):
            await r.execute(status_proposal())
        failed = await r.row(status_proposal())
        r.forge.set_status = real
        outcome = await r.execute(status_proposal())

    assert (failed.status, failed.sent) == ("failed", True)
    assert outcome.status == "executed"
    assert len(r.forge.writes) == 1
    expected = ["failed", "executed"] if applied else ["failed", "failed", "executed"]
    assert r.statuses() == expected


async def test_no_effect_closure_is_recorded_once(tmp_path):
    async with rig(tmp_path) as r:
        await crash(r, status_proposal(), applied=False)
        key = status_proposal().idempotency_key
        first = await r.runtime.gateway.reconcile(key)
        second = await r.runtime.gateway.reconcile(key)
        executed = await r.execute(status_proposal())

    assert (first.status, first.detail) == (second.status, second.detail)
    assert (first.status, first.detail) == ("failed", "RECONCILED_NO_EFFECT")
    assert executed.status == "executed"
    assert r.statuses() == ["failed", "executed"]


@pytest.mark.parametrize("refusal", ["kill", "policy"])
async def test_sent_row_never_gets_a_nothing_sent_status(tmp_path, refusal):
    async with rig(tmp_path) as r:
        await crash(r, status_proposal(), applied=True)
        again = status_proposal()
        if refusal == "kill":
            await r.runtime.killswitch.engage("stop", "operator")
            with pytest.raises(KillSwitchEngaged):
                await r.execute(again)
        else:
            tampered = again.model_copy(update={"params": again.params | {"sha": "e" * 40}})
            await r.execute(tampered)
        row = await r.row(again)

    assert (row.status, row.sent) == ("attempted", True)
    assert r.statuses()[-1] in {"blocked_kill_switch", "blocked_policy"}


async def test_reconcile_reads_bypass_admission_gate(tmp_path):
    async with rig(tmp_path) as r:
        await crash(r, status_proposal(), applied=True)
        await r.runtime.killswitch.engage("stop", "operator")
        outcome = await r.runtime.gateway.reconcile(status_proposal().idempotency_key)

    assert outcome.status == "executed"
    assert sends(r, status_proposal()) == 1


def changed(path: str, status: str = "modified", previous: str | None = None) -> ChangedFile:
    return ChangedFile(path=path, status=status, previous_path=previous)


def compared(r: Rig, sha: str, *changes: ChangedFile, truncated: bool = False) -> None:
    r.forge.comparisons[(r.trigger.head_sha, sha)] = (changes, truncated)


def failing(r: Rig, read: str) -> None:
    async def fail(*args):
        raise ForgeRetryableError("down", status=503)

    setattr(r.forge, read, fail)


def hanging_compare(r: Rig, sha: str) -> None:
    """A read that outlives the reconciliation time limit."""
    real = r.runtime.inflight.run_reconcile

    async def hang(*args):
        await asyncio.Event().wait()

    r.forge.compare_paths = hang
    r.runtime.inflight.run_reconcile = lambda coro: real(coro, timeout_s=SHORT_TIMEOUT_S)


CONFLICTS = {
    "a-second-parent": lambda r, sha: r.forge.commits.update(
        {sha: ((r.trigger.head_sha, "e" * 40), "tree")}
    ),
    "b-other-parent": lambda r, sha: r.forge.commits.update({sha: (("e" * 40,), "tree")}),
    "c-extra-path": lambda r, sha: compared(r, sha, changed("AGENTS.md"), changed("run.sh")),
    "d-path-missing": lambda r, sha: compared(r, sha),
    "e-one-byte": lambda r, sha: r.forge.files.update({(sha, "AGENTS.md"): REPAIRED + " "}),
    "f-rename": lambda r, sha: compared(r, sha, changed("AGENTS.md", "renamed", "OLD.md")),
    "f-added": lambda r, sha: compared(r, sha, changed("AGENTS.md", "added")),
    "g-truncated": lambda r, sha: compared(r, sha, changed("AGENTS.md"), truncated=True),
    "h-commit-read": lambda r, sha: failing(r, "get_commit"),
    "h-compare-read": lambda r, sha: failing(r, "compare_paths"),
    "h-file-read": lambda r, sha: failing(r, "read_file"),
    "h-file-absent": lambda r, sha: r.forge.files.pop((sha, "AGENTS.md")),
    "h-timeout": hanging_compare,
}


async def test_reconcile_branch_accepts_exact_planned_commit(tmp_path):
    two = {"AGENTS.md": REPAIRED, "docs/CLAUDE.md": REPAIRED}
    action = branch_proposal(files=two)
    head = {"AGENTS.md": AGENTS, "docs/CLAUDE.md": AGENTS}
    async with rig(tmp_path, files=head) as r:
        await crash(r, action, applied=True)
        sha = r.forge.refs[planned(r.trigger)]
        outcome = await r.execute(action)
        row = await r.row(action)
        pull = await r.execute(pull_proposal())

    assert (outcome.status, outcome.forge_ref) == ("executed", sha)
    assert (row.status, row.forge_ref) == ("executed", sha)
    assert pull.status == "executed"
    assert sends(r, action) == 1


@pytest.mark.parametrize("tamper", CONFLICTS.values(), ids=CONFLICTS.keys())
async def test_reconcile_branch_conflict_cases(tmp_path, tamper):
    """AC17 (a)-(h): anything but the exact planned commit fails closed."""
    async with rig(tmp_path) as r:
        await crash(r, branch_proposal(), applied=True)
        sha = r.forge.refs[planned(r.trigger)]
        tamper(r, sha)
        with pytest.raises(BranchTampered):
            await act.run(acting_context(r, branch_proposal(), pull_proposal()))
        row = await r.row(branch_proposal())
        pull = await r.execute(pull_proposal())

    assert (row.status, row.detail) == ("failed", "BRANCH_CONFLICT")
    assert (pull.status, pull.detail) == ("blocked_policy", "NO_REPAIR_BRANCH")
    assert r.forge.prs == {}
    assert r.forge.refs[planned(r.trigger)] == sha, "no overwrite"
    assert sends(r, branch_proposal()) == 1


async def test_failed_ref_read_leaves_the_branch_unknown(tmp_path):
    """Until the ref is known to exist, a failed read decides nothing."""
    async with rig(tmp_path) as r:
        await crash(r, branch_proposal(), applied=True)
        failing(r, "get_ref_sha")
        outcome = await r.execute(branch_proposal())

    assert outcome.status == "cancel_outcome_unknown"
    assert sends(r, branch_proposal()) == 1


async def test_kill_after_send_with_a_conflicting_commit(tmp_path):
    async with rig(tmp_path) as r:
        call = await in_flight(r, branch_proposal(), applied=True)
        compared(r, r.forge.refs[planned(r.trigger)], changed("run.sh"))
        await r.runtime.killswitch.engage("stop", "operator")
        with pytest.raises(KillSwitchEngaged):
            await asyncio.wait_for(call, DEADLINE_S)
        row = await r.row(branch_proposal())

    assert (row.status, row.detail) == ("failed", "BRANCH_CONFLICT")


@pytest.mark.parametrize(
    ("posted", "expected_sends"),
    [
        ("<!-- contextproof:summary -->\nall good\nPosted by ContextProof Agent (automation)", 1),
        (
            "<!-- contextproof:summary -->\nolder report\nPosted by ContextProof Agent (automation)",
            2,
        ),
    ],
)
async def test_comment_compared_without_its_footer(tmp_path, posted, expected_sends):
    async with rig(tmp_path) as r:
        await crash(r, comment_proposal(), applied=True)
        r.forge.comments[(r.trigger.pr_number, "<!-- contextproof:summary -->")] = ("c", posted)
        outcome = await r.execute(comment_proposal())

    assert outcome.status == "executed"
    assert sends(r, comment_proposal()) == expected_sends


async def test_large_content_reconciles_from_the_stored_row(tmp_path):
    large = REPAIRED + "x" * LARGE_BODY_CHARS + "\n"
    big_branch = branch_proposal(files={"AGENTS.md": large}, scope={"AGENTS.md": [[3, 5]]})
    big_comment = comment_proposal(text="y" * LARGE_BODY_CHARS)
    wide = repair_plan({"AGENTS.md": [(3, 5)]})
    async with rig(tmp_path, files={"AGENTS.md": AGENTS + "old\n"}, plan=wide) as r:
        for action in (big_branch, big_comment):
            await crash(r, action, applied=True)
            assert (await r.runtime.gateway.reconcile(action.idempotency_key)).status == "executed"


async def test_reconcile_unknown_key_refused(tmp_path):
    async with rig(tmp_path) as r:
        with pytest.raises(PolicyViolation, match="no action"):
            await r.runtime.gateway.reconcile("missing")


async def test_reconcile_of_a_settled_row_reads_and_records_nothing(tmp_path):
    async with rig(tmp_path) as r:
        executed = await r.execute(status_proposal())
        break_reads(r)
        stored = await r.runtime.gateway.reconcile(executed.idempotency_key)

    assert stored == executed
    assert r.statuses() == ["executed"]
