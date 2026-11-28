"""Restart, graceful shutdown and rerun.

The gateway is still the WP-01 stub (WP-10 builds it), so `RowGateway` stands in for the
parts these tests need: action rows, create-once skips, a grace gate and reconciliation.
"""

import asyncio
import json
from typing import ClassVar

import pytest

from contextproof_agent.actions.gateway import ActionGateway
from contextproof_agent.actions.reconcile import expected_content
from contextproof_agent.cli import main
from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import ForgePermanentError, ShutdownCancelled
from contextproof_agent.domain.models import (
    ActionType,
    ActOutput,
    ClassifyStageOutput,
    PlanOutput,
)
from contextproof_agent.runtime import wiring
from contextproof_agent.runtime.state_machine import STAGE_STATES, RunState
from tests.helpers.builders import HEAD_SHA, SECRET, make_snapshot, make_trigger
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider

DEADLINE_S = 5
OTHER_SHA = "e" * 40
BRANCH = "contextproof/repair/pr-7-bbbbbbb"
CREATE_ONCE = (ActionType.CREATE_REPAIR_BRANCH, ActionType.OPEN_PULL_REQUEST)
CONTEXTS = ("contextproof/memory", "contextproof/policy-guard")


class RowGateway(ActionGateway):
    reconciled: ClassVar[list[str]] = []
    grace: ClassVar[asyncio.Event | None] = None
    waiting: ClassVar[asyncio.Event | None] = None

    async def _send(self, job, proposal, params):
        if self.grace and proposal.action_type == ActionType.SET_STATUS:
            self.waiting.set()
            await self.grace.wait()
        return await super()._send(job, proposal, params)

    async def reconcile(self, idempotency_key):
        self.reconciled.append(idempotency_key)
        return await super().reconcile(idempotency_key)


class Hooked:
    def __init__(self, stage, hooks: dict) -> None:
        self.name = stage.name
        self.stage = stage
        self.hooks = hooks

    async def run(self, ctx):
        if hook := self.hooks.pop(self.name, None):
            await hook(ctx)
        return await self.stage.run(ctx)


@pytest.fixture
def boot(tmp_path, monkeypatch):
    built, hooks = [], {}
    stages = tuple(Hooked(stage, hooks) for stage in wiring.STAGES)
    monkeypatch.setattr(wiring, "STAGES", stages)
    monkeypatch.setattr(wiring, "ActionGateway", RowGateway)
    monkeypatch.setattr(RowGateway, "reconciled", [])
    env = {
        "GITHUB_WEBHOOK_SECRET": SECRET,
        "CPA_DB_PATH": str(tmp_path / "recovery.db"),
        "CPA_ACTION_GRACE_MS": "0",
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    def start(forge=None, **extra):
        runtime = wiring.build_runtime(
            load_settings(env | extra),
            forge=forge or FakeForge(make_snapshot()),
            provider=ScriptedProvider(),
        )
        built.append(runtime)
        return runtime

    def restart(runtime):
        """Close this process's runtime; the next `start` sees only the database."""
        built.remove(runtime)
        runtime.close()

    start.hooks, start.restart = hooks, restart
    yield start
    for runtime in built:
        runtime.close()


async def enqueue(runtime) -> str:
    return (await runtime.jobs.create_or_get(make_trigger()))[0]


async def state_of(runtime, job_id) -> str:
    return (await runtime.jobs.get(job_id)).state


def names(forge) -> list[str]:
    return [name for name, _ in forge.writes]


async def stop_at(boot, runtime, stage: str) -> None:
    """Run the worker until `stage` is about to run, then shut down gracefully."""
    stop = asyncio.Event()

    async def shut_down(ctx):
        stop.set()
        raise ShutdownCancelled("model", 0)

    boot.hooks[stage] = shut_down
    await asyncio.wait_for(runtime.worker.run_forever(stop), DEADLINE_S)


async def test_restart_resumes_from_checkpoint(boot):
    first = boot()
    job_id = await enqueue(first)
    await stop_at(boot, first, "CLASSIFYING")
    assert await state_of(first, job_id) == RunState.CLASSIFYING
    boot.restart(first)

    second = boot(first.forge)
    assert await second.worker.recover_on_startup() == 1
    assert await second.worker.run_once()

    assert await state_of(second, job_id) == RunState.DONE
    query = "SELECT stage FROM stage_results WHERE job_id = ?"
    rows = await second.db.read(lambda c: c.execute(query, (job_id,)).fetchall())
    assert sorted(row["stage"] for row in rows) == sorted(STAGE_STATES)
    assert await second.jobs.stage_output(job_id, "CLASSIFYING", ClassifyStageOutput)
    events = second.audit.events  # persisted, so it also holds the first process's events
    after = events[next(i for i, e in enumerate(events) if e.type == "run.recovered") :]
    started = [e.payload["stage"] for e in after if e.type == "run.stage_started"]
    assert started[0] == "VERIFYING"


async def test_graceful_shutdown_leaves_job_in_stage(boot, monkeypatch):
    runtime = boot()
    monkeypatch.setattr(RowGateway, "grace", asyncio.Event())
    monkeypatch.setattr(RowGateway, "waiting", asyncio.Event())
    job_id = await enqueue(runtime)
    stop = asyncio.Event()
    worker = asyncio.create_task(runtime.worker.run_forever(stop))
    # The first held write is the first status, after the repair and the comment.
    await asyncio.wait_for(RowGateway.waiting.wait(), DEADLINE_S)

    stop.set()
    await asyncio.wait_for(worker, DEADLINE_S)

    assert await state_of(runtime, job_id) == RunState.REPORTING
    types = [e.type for e in runtime.audit.events]
    assert types[-1] == "system.stopped" and "run.halted" not in types
    assert "set_status" not in names(runtime.forge)
    query = "SELECT status FROM actions WHERE action_type = 'set_status'"
    rows = await runtime.db.read(lambda c: c.execute(query).fetchall())
    assert [row["status"] for row in rows] == ["cancelled"]
    boot.restart(runtime)

    monkeypatch.setattr(RowGateway, "grace", None)
    second = boot(runtime.forge)
    await second.worker.run_once()

    assert await state_of(second, job_id) == RunState.DONE
    assert [a["context"] for n, a in second.forge.writes if n == "set_status"] == list(CONTEXTS)
    assert names(second.forge).count("upsert_comment") == 1


async def test_shutdown_during_the_grace_wait_stays_in_acting(boot):
    """AC11 on the gateway's own grace wait, with no instrumentation."""
    first = boot(CPA_ACTION_GRACE_MS="30000")
    job_id = await enqueue(first)
    stop = asyncio.Event()
    worker = asyncio.create_task(first.worker.run_forever(stop))
    async with asyncio.timeout(DEADLINE_S):
        while not any(event.type == "action.pending" for event in first.audit.events):
            await asyncio.sleep(0.01)

    stop.set()
    await asyncio.wait_for(worker, DEADLINE_S)

    assert await state_of(first, job_id) == RunState.ACTING
    assert first.forge.writes == []
    query = "SELECT status, sent FROM actions"
    rows = await first.db.read(lambda c: c.execute(query).fetchall())
    assert [tuple(row) for row in rows] == [("cancelled", 0)]
    assert "run.halted" not in [event.type for event in first.audit.events]
    boot.restart(first)

    second = boot(first.forge)
    await second.worker.run_once()

    assert await state_of(second, job_id) == RunState.DONE
    assert names(second.forge).count("create_repair_branch") == 1


async def test_shutdown_between_stages_starts_no_further_stage(boot):
    runtime = boot()
    job_id = await enqueue(runtime)
    stop = asyncio.Event()

    async def ask_to_stop(ctx):
        stop.set()

    boot.hooks["EXTRACTING"] = ask_to_stop
    await asyncio.wait_for(runtime.worker.run_forever(stop), DEADLINE_S)

    assert await state_of(runtime, job_id) == RunState.EVIDENCE
    assert runtime.forge.writes == []


async def test_restart_reconciles_attempted_branch(boot):
    first = boot()
    job_id = await enqueue(first)
    await stop_at(boot, first, "ACTING")
    plan = await first.jobs.stage_output(job_id, "PLANNING", PlanOutput)
    branch = plan.proposals[0]
    await first.actions.mark_attempted(
        branch.idempotency_key,
        job_id=job_id,
        action_type=branch.action_type,
        params=branch.params | expected_content(branch.action_type, branch.params),
    )
    await first.actions.mark_sent(branch.idempotency_key)
    files = json.loads(branch.params["files"])
    await first.forge.create_repair_branch(None, BRANCH, HEAD_SHA, files, "crash")
    first.forge.writes.clear()
    sha = first.forge.refs[BRANCH]
    first.forge.files |= {(sha, path): text for path, text in files.items()}
    first.forge.files |= {(HEAD_SHA, path): text for path, text in files.items()}
    boot.restart(first)

    second = boot(first.forge)
    await second.worker.run_once()

    assert await state_of(second, job_id) == RunState.DONE
    assert RowGateway.reconciled == [branch.idempotency_key]
    assert "create_repair_branch" not in names(second.forge)
    row = await second.actions.get(branch.idempotency_key)
    assert (row.status, row.forge_ref) == ("executed", sha)


async def test_rerun_halted_reaches_done(boot):
    runtime = boot()
    first = await enqueue(runtime)

    async def engage(ctx):
        await runtime.killswitch.engage("stop", "operator")

    boot.hooks["REPORTING"] = engage
    await runtime.worker.run_once()
    assert await state_of(runtime, first) == RunState.HALTED
    await runtime.killswitch.release("go", "operator")
    before = len(runtime.forge.writes)

    second = await runtime.jobs.create_next_attempt(first)
    await runtime.worker.run_once()

    assert await state_of(runtime, second) == RunState.DONE
    assert names(runtime.forge)[before:] == ["upsert_comment", "set_status", "set_status"]
    acted = await runtime.jobs.stage_output(second, "ACTING", ActOutput)
    assert [(o.action_type, o.status) for o in acted.outcomes] == [
        (kind, "skipped_duplicate") for kind in CREATE_ONCE
    ]


async def fail_once(ctx):
    raise ForgePermanentError("no")


async def test_rerun_after_failed_overwrites_error_statuses(boot):
    runtime = boot()
    first = await enqueue(runtime)
    boot.hooks["PLANNING"] = fail_once
    await runtime.worker.run_once()
    assert {runtime.forge.statuses[HEAD_SHA, c][0] for c in CONTEXTS} == {"error"}

    second, created = await runtime.jobs.create_or_get(make_trigger())  # redelivery
    await runtime.worker.run_once()

    assert created and second != first
    assert await state_of(runtime, second) == RunState.DONE
    assert {runtime.forge.statuses[HEAD_SHA, c][0] for c in CONTEXTS} == {"success"}


async def test_rerun_restores_success_after_intervening_error(boot, monkeypatch):
    runtime = boot()
    first = await enqueue(runtime)
    real = runtime.forge.set_status
    refusals = [ForgePermanentError("policy-guard refused")]

    async def refuse_policy_guard_once(repo, sha, context, state, description):
        if context == CONTEXTS[1] and refusals:
            raise refusals.pop()
        await real(repo, sha, context, state, description)

    monkeypatch.setattr(runtime.forge, "set_status", refuse_policy_guard_once)
    await runtime.worker.run_once()

    assert await state_of(runtime, first) == RunState.FAILED
    memory = [a["state"] for _, a in runtime.forge.writes if a.get("context") == CONTEXTS[0]]
    assert memory == ["success", "error"]
    assert runtime.forge.statuses[HEAD_SHA, CONTEXTS[1]][0] == "error"

    second = await runtime.jobs.create_next_attempt(first)
    await runtime.worker.run_once()

    assert await state_of(runtime, second) == RunState.DONE
    assert {runtime.forge.statuses[HEAD_SHA, c][0] for c in CONTEXTS} == {"success"}


async def halted(runtime) -> str:
    job_id = await enqueue(runtime)
    await runtime.jobs.transition(job_id, RunState.HALTED)
    return job_id


async def rerun(job_id: str) -> int:
    return await asyncio.to_thread(main, ["rerun", job_id])


async def test_rerun_only_latest_attempt(boot, capsys):
    runtime = boot()
    first = await halted(runtime)
    assert await rerun(first) == 0
    second = capsys.readouterr().out.split()[-1]
    assert await state_of(runtime, second) == RunState.QUEUED

    assert await rerun(first) == 1
    assert second in capsys.readouterr().err
    assert await rerun(second) == 1  # QUEUED, not FAILED or HALTED
    assert await rerun("run_missing") == 1


async def test_rerun_attempt_limit(boot, monkeypatch, capsys):
    monkeypatch.setenv("CPA_MAX_ATTEMPTS_PER_JOB_KEY", "1")
    runtime = boot()

    assert await rerun(await halted(runtime)) == 1
    assert "attempt limit 1" in capsys.readouterr().err


async def test_historical_rerun_superseded_no_writes(boot):
    runtime = boot()
    first = await halted(runtime)
    runtime.forge.pr_head = OTHER_SHA
    assert await rerun(first) == 0

    await runtime.worker.run_once()

    latest = await runtime.jobs.latest_for_pr("local/demo-repo", 7)
    assert latest.state == RunState.SUPERSEDED and latest.attempt_no == 2
    assert runtime.forge.writes == []
