import asyncio
import hashlib

import pytest

from contextproof_agent.domain.errors import PolicyViolation
from contextproof_agent.domain.models import ActionOutcome, ActionType
from contextproof_agent.store.actions import ActionStore
from contextproof_agent.store.jobs import JobStore
from tests.helpers.builders import make_trigger
from tests.helpers.store import append_linked

STATUS = ActionType.SET_STATUS
LARGE = "x" * (64 * 1024 + 1)


@pytest.fixture
async def run_id(db):
    job_id, _ = await JobStore(db).create_or_get(make_trigger())
    return job_id


@pytest.fixture
def actions(db):
    return ActionStore(db)


def outcome(key, status, forge_ref=None):
    return ActionOutcome(
        idempotency_key=key, action_type=STATUS, status=status, detail="d", forge_ref=forge_ref
    )


async def attempt(actions, run_id, key, params=None):
    await actions.mark_attempted(
        key, job_id=run_id, action_type=STATUS, params=params or {"state": "success"}
    )


async def test_action_lifecycle(actions, run_id, clock):
    await attempt(actions, run_id, "k1")
    first = await actions.get("k1")
    assert (first.status, first.sent, first.finished_at) == ("attempted", False, None)
    await actions.mark_sent("k1")
    assert (await actions.get("k1")).sent is True
    await actions.mark_outcome("k1", outcome("k1", "executed", "url"))

    row = await actions.get("k1")
    assert (row.status, row.forge_ref, row.params) == ("executed", "url", {"state": "success"})
    assert row.finished_at == clock()
    assert await actions.get("missing") is None


async def test_cancel_requested_is_not_finished(actions, run_id):
    await attempt(actions, run_id, "k1")
    await actions.mark_sent("k1")
    await actions.mark_outcome("k1", outcome("k1", "cancel_requested"))
    assert (await actions.get("k1")).finished_at is None
    await actions.mark_outcome("k1", outcome("k1", "cancelled_before_effect"))
    assert (await actions.get("k1")).finished_at is not None


async def test_retaken_row_resets_sent(actions, run_id):
    await attempt(actions, run_id, "k1")
    await actions.mark_sent("k1")
    await actions.mark_outcome("k1", outcome("k1", "failed"))
    await attempt(actions, run_id, "k1")
    row = await actions.get("k1")
    assert (row.status, row.sent, row.forge_ref) == ("attempted", False, None)


@pytest.mark.parametrize("final", ["executed", "executed_before_cancel"])
async def test_executed_row_is_never_overwritten(actions, run_id, final):
    await attempt(actions, run_id, "k1")
    await actions.mark_outcome("k1", outcome("k1", final, "url"))

    with pytest.raises(PolicyViolation):
        await attempt(actions, run_id, "k1")
    with pytest.raises(PolicyViolation):
        await actions.mark_outcome("k1", outcome("k1", "skipped_duplicate"))
    with pytest.raises(PolicyViolation):
        await actions.mark_sent("k1")
    assert (await actions.get("k1")).status == final


async def test_marks_require_an_attempt(actions):
    with pytest.raises(PolicyViolation):
        await actions.mark_sent("never")
    with pytest.raises(PolicyViolation):
        await actions.mark_outcome("never", outcome("never", "executed"))


@pytest.mark.parametrize("mark", ["attempted", "sent", "outcome"])
async def test_hook_failure_rolls_back_the_mark(actions, run_id, db, mark):
    if mark != "attempted":
        await attempt(actions, run_id, "k1")

    def hook(conn):
        append_linked(conn, {})
        raise RuntimeError("audit write failed")

    with pytest.raises(RuntimeError):
        if mark == "attempted":
            await actions.mark_attempted(
                "k1", job_id=run_id, action_type=STATUS, params={}, hook=hook
            )
        elif mark == "sent":
            await actions.mark_sent("k1", hook=hook)
        else:
            await actions.mark_outcome("k1", outcome("k1", "executed"), hook=hook)

    row = await actions.get("k1")
    assert row is None if mark == "attempted" else (row.status, row.sent) == ("attempted", False)
    assert (
        await db.read(lambda c: c.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]) == 0
    )


@pytest.mark.parametrize(
    "status",
    [
        "executed",
        "cancelled",
        "cancel_requested",
        "cancelled_before_effect",
        "executed_before_cancel",
        "cancel_outcome_unknown",
    ],
)
async def test_caps_count_cancel_states(actions, run_id, status):
    await attempt(actions, run_id, "k1")
    await actions.mark_outcome("k1", outcome("k1", status))
    assert await actions.count_for_caps(run_id, STATUS) == 1


async def test_caps_count_failed_status(actions, run_id):
    await attempt(actions, run_id, "k1")
    await actions.mark_outcome("k1", outcome("k1", "failed"))
    await attempt(actions, run_id, "k2")
    assert await actions.count_for_caps(run_id, STATUS) == 2
    assert await actions.count_for_caps(run_id, ActionType.UPSERT_COMMENT) == 0
    assert await actions.count_for_caps("run_other", STATUS) == 0


@pytest.mark.parametrize("status", ["blocked_policy", "blocked_kill_switch", "skipped_duplicate"])
async def test_caps_ignore_blocked_and_skipped(actions, run_id, status):
    await attempt(actions, run_id, "k1")
    await actions.mark_outcome("k1", outcome("k1", status))
    assert await actions.count_for_caps(run_id, STATUS) == 0


async def test_large_action_params_stored_as_hash(actions, run_id):
    await attempt(actions, run_id, "k1", {"body": LARGE, "pr_number": 7, "title": "t"})
    params = (await actions.get("k1")).params

    assert params["body"] == {
        "sha256": hashlib.sha256(LARGE.encode()).hexdigest(),
        "length": len(LARGE),
    }
    assert (params["pr_number"], params["title"]) == (7, "t")


DISPATCHED = ["attempted", "cancel_requested", "cancel_outcome_unknown"]
NOTHING_SENT = ["cancelled", "blocked_policy", "blocked_kill_switch", "skipped_duplicate"]


async def dispatched(actions, run_id, status):
    await attempt(actions, run_id, "k1")
    await actions.mark_sent("k1")
    if status != "attempted":
        await actions.mark_outcome("k1", outcome("k1", status))


@pytest.mark.parametrize("status", [*DISPATCHED, "failed", "cancelled_before_effect"])
async def test_sent_row_guards(actions, run_id, status):
    await dispatched(actions, run_id, status)
    before = await actions.get("k1")
    assert before.sent is True

    for claim in NOTHING_SENT:
        with pytest.raises(PolicyViolation):
            await actions.mark_outcome("k1", outcome("k1", claim))
    if status in DISPATCHED:
        with pytest.raises(PolicyViolation):
            await attempt(actions, run_id, "k1", {"state": "failure"})
    assert await actions.get("k1") == before


async def test_crashed_dispatch_closed_as_failed_then_retaken(actions, run_id):
    """ADR-023: reconciliation found no effect, so the gateway closes and retakes the row."""
    await dispatched(actions, run_id, "attempted")
    await actions.mark_outcome("k1", outcome("k1", "failed"))
    await attempt(actions, run_id, "k1")
    row = await actions.get("k1")
    assert (row.status, row.sent) == ("attempted", False)


@pytest.mark.parametrize("status", DISPATCHED)
async def test_unsent_row_can_be_retaken(actions, run_id, status):
    await attempt(actions, run_id, "k1")
    if status != "attempted":
        await actions.mark_outcome("k1", outcome("k1", status))
    await attempt(actions, run_id, "k1")
    assert (await actions.get("k1")).status == "attempted"


@pytest.mark.parametrize("resolved", ["cancelled_before_effect", "failed"])
async def test_sent_row_can_be_retaken_after_a_resolving_outcome(actions, run_id, resolved):
    await dispatched(actions, run_id, "cancel_requested")
    await actions.mark_outcome("k1", outcome("k1", resolved))
    await attempt(actions, run_id, "k1")
    assert (await actions.get("k1")).status == "attempted"


async def test_concurrent_retakes_never_clear_a_sent_row(actions, run_id):
    await dispatched(actions, run_id, "attempted")
    results = await asyncio.gather(
        *(attempt(actions, run_id, "k1") for _ in range(20)), return_exceptions=True
    )
    assert all(isinstance(result, PolicyViolation) for result in results)
    assert (await actions.get("k1")).sent is True
