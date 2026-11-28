"""Transitions, guards and degraded paths of the worker, one run at a time."""

import asyncio
import sys
from types import SimpleNamespace

import pytest

from contextproof_agent.cli import main
from contextproof_agent.cli.serve import run_service
from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import (
    BudgetExceeded,
    ForgeRetryableError,
    ModelPermanentError,
    ModelRetryableError,
)
from contextproof_agent.domain.models import (
    ActionOutcome,
    ActOutput,
    ClassifyStageOutput,
    Label,
    PlanOutput,
    VerifyStageOutput,
)
from contextproof_agent.pipeline import classify
from contextproof_agent.pipeline.report import SUMMARY_MARKER
from contextproof_agent.runtime import wiring, worker
from contextproof_agent.runtime.state_machine import RunState
from tests.helpers.builders import SECRET, make_snapshot, make_trigger
from tests.helpers.clock import FrozenClock
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider

OTHER_SHA = "e" * 40
DEADLINE_S = 5


class Spy:
    """A real stage that records what it was given and can act first."""

    def __init__(self, stage, before=None) -> None:
        self.name = stage.name
        self.stage = stage
        self.before = before
        self.runs = []

    async def run(self, ctx):
        self.runs.append((ctx.existing_repair_pr, dict(ctx.outputs)))
        if self.before:
            await self.before(ctx)
        return await self.stage.run(ctx)


def env(tmp_path, **extra) -> dict[str, str]:
    return {
        "GITHUB_WEBHOOK_SECRET": SECRET,
        "CPA_DB_PATH": str(tmp_path / "worker.db"),
        "CPA_ACTION_GRACE_MS": "0",
    } | extra


@pytest.fixture
def boot(tmp_path, monkeypatch):
    built = []

    def start(*, snapshot=None, provider=None, before=None, clock=None):
        spies = {stage.name: Spy(stage) for stage in wiring.STAGES}
        for name, action in (before or {}).items():
            spies[name].before = action
        with monkeypatch.context() as patched:
            patched.setattr(wiring, "STAGES", tuple(spies.values()))
            runtime = wiring.build_runtime(
                load_settings(env(tmp_path)),
                forge=FakeForge(snapshot or make_snapshot()),
                provider=provider or ScriptedProvider(),
            )
        if clock:
            runtime.db.now = clock
        built.append(runtime)
        return runtime, spies

    yield start
    for runtime in built:
        runtime.close()


async def enqueue(runtime, **trigger) -> str:
    return (await runtime.jobs.create_or_get(make_trigger(**trigger)))[0]


async def finish(runtime, job_id: str):
    await runtime.worker.run_once()
    return await runtime.jobs.get(job_id)


def statuses(runtime) -> list[tuple[str, str]]:
    writes = runtime.forge.writes
    return [(a["context"], a["state"]) for name, a in writes if name == "set_status"]


def summary_comment(runtime) -> str:
    return runtime.forge.comments[7, SUMMARY_MARKER][1]


def raising(error):
    async def action(ctx):
        raise error

    return action


async def test_no_instruction_files_skipped_t3(boot):
    snapshot = make_snapshot().model_copy(
        update={"instruction_files_base": {}, "instruction_files_head": {}}
    )
    runtime, spies = boot(snapshot=snapshot)

    job = await finish(runtime, await enqueue(runtime))

    assert job.state == RunState.SKIPPED
    assert spies["EVIDENCE"].runs == []
    assert statuses(runtime) == [("contextproof/memory", "success")]
    assert [name for name, _ in runtime.forge.writes] == ["set_status"]


@pytest.mark.parametrize(
    ("update", "reason"),
    [
        ({"changeset_too_large": True}, "CHANGESET_TOO_LARGE"),
        (
            {
                "instruction_files_base": {},
                "instruction_files_head": {},
                "oversized_files": ("AGENTS.md",),
            },
            "INPUT_TOO_LARGE",
        ),
    ],
)
async def test_unanalysable_input_goes_to_reporting_t4(boot, update, reason):
    runtime, spies = boot(snapshot=make_snapshot().model_copy(update=update))

    job = await finish(runtime, await enqueue(runtime))

    assert job.state == RunState.DONE
    assert spies["EVIDENCE"].runs == [] and len(spies["REPORTING"].runs) == 1
    degraded = [e.payload["reason_code"] for e in runtime.audit.events if e.type == "run.degraded"]
    assert degraded == [reason]


async def test_no_model_path_t6(boot, monkeypatch):
    monkeypatch.setattr(classify, "needs_model", lambda bundle: False)
    provider = ScriptedProvider()
    runtime, spies = boot(provider=provider)

    job = await finish(runtime, await enqueue(runtime))

    assert job.state == RunState.DONE and provider.requests == []
    outputs = spies["PLANNING"].runs[0][1]
    assert outputs["CLASSIFYING"] == ClassifyStageOutput(
        verdicts=(), usage=(), degraded_reason=None
    )
    assert outputs["VERIFYING"] == VerifyStageOutput(results=(), usage=(), failed=False)


async def test_exhausted_budget_skips_the_model_t7(boot):
    provider = ScriptedProvider()
    runtime, spies = boot(provider=provider)
    job_id = await enqueue(runtime)
    spend = (
        "INSERT INTO model_calls (call_id, job_id, role, provider, model, request_hash,"
        " input_tokens, output_tokens, cost_usd, outcome, started_at, finished_at)"
        " VALUES ('c1', ?, 'classify', 'anthropic', 'm', 'h', 0, 0, 99, 'ok', ?, ?)"
    )
    now = runtime.db.now()
    await runtime.db.write(lambda conn: conn.execute(spend, (job_id, now, now)))

    job = await finish(runtime, job_id)

    assert job.state == RunState.DONE and provider.requests == []
    degraded = spies["PLANNING"].runs[0][1]["CLASSIFYING"].degraded_reason
    assert degraded == "BUDGET_EXCEEDED"


async def test_ledger_spend_is_copied_onto_the_job(boot):
    async def spend(ctx):
        row = (
            "INSERT INTO model_calls (call_id, job_id, role, provider, model, request_hash,"
            " input_tokens, output_tokens, cost_usd, outcome, started_at, finished_at)"
            " VALUES ('c1', ?, 'classify', 'anthropic', 'm', 'h', 0, 0, 0.25, 'ok', 't', 't')"
        )
        await runtime.db.write(lambda conn: conn.execute(row, (ctx.run_id,)))

    runtime, _spies = boot(before={"CLASSIFYING": spend})

    job = await finish(runtime, await enqueue(runtime))

    assert (job.state, job.cost_usd) == (RunState.DONE, 0.25)


async def test_nothing_flagged_skips_verification_t10(boot):
    runtime, spies = boot(provider=ScriptedProvider(default=Label.VALID))

    job = await finish(runtime, await enqueue(runtime))

    assert job.state == RunState.DONE
    assert spies["VERIFYING"].runs == [] and spies["ACTING"].runs == []
    assert spies["REPORTING"].runs[0][1]["ACTING"] == ActOutput(outcomes=())


@pytest.mark.parametrize(
    ("error", "reason"),
    [(BudgetExceeded("spent"), "BUDGET_EXCEEDED"), (ModelPermanentError("x"), "MODEL_UNAVAILABLE")],
)
async def test_classifier_failure_degrades_t10(boot, error, reason):
    runtime, spies = boot(before={"CLASSIFYING": raising(error)})

    job = await finish(runtime, await enqueue(runtime))

    assert job.state == RunState.DONE and spies["VERIFYING"].runs == []
    assert spies["PLANNING"].runs[0][1]["CLASSIFYING"].degraded_reason == reason


async def test_classifier_retries_exhausted_degrades(boot):
    clock = FrozenClock()
    runtime, spies = boot(before={"CLASSIFYING": raising(ModelRetryableError("x"))}, clock=clock)
    job_id = await enqueue(runtime)

    for _ in range(3):
        job = await finish(runtime, job_id)
        clock.advance(60)

    assert job.state == RunState.DONE and len(spies["CLASSIFYING"].runs) == 3


async def test_verifier_failure_marks_output_failed_t11(boot):
    runtime, spies = boot(before={"VERIFYING": raising(ModelPermanentError("x"))})

    job = await finish(runtime, await enqueue(runtime))

    assert job.state == RunState.DONE
    assert spies["PLANNING"].runs[0][1]["VERIFYING"].failed is True


async def test_failed_run_sets_error_statuses(boot):
    runtime, _ = boot(before={"EVIDENCE": raising(RuntimeError("boom"))})

    job = await finish(runtime, await enqueue(runtime))

    assert (job.state, job.reason_code) == (RunState.FAILED, "UNEXPECTED_ERROR")
    assert statuses(runtime) == [
        ("contextproof/memory", "error"),
        ("contextproof/policy-guard", "error"),
    ]
    assert not await runtime.worker.run_once()


async def test_halted_sets_no_status(boot):
    async def engage(ctx):
        await runtime.killswitch.engage("mid-run", "operator")

    runtime, spies = boot(before={"EVIDENCE": engage})

    job = await finish(runtime, await enqueue(runtime))

    assert job.state == RunState.HALTED
    assert runtime.forge.writes == [] and spies["CLASSIFYING"].runs == []


async def test_error_while_engaged_halts_instead_of_retrying(boot):
    async def engage_and_fail(ctx):
        await runtime.killswitch.engage("mid-run", "operator")
        raise ForgeRetryableError("later")

    runtime, _ = boot(before={"EVIDENCE": engage_and_fail})

    assert (await finish(runtime, await enqueue(runtime))).state == RunState.HALTED


async def test_retry_after_honoured_and_long_retry_after_fails(boot):
    clock = FrozenClock()
    waits = [ForgeRetryableError("later", retry_after_s=100)]

    async def limited(ctx):
        if waits:
            raise waits.pop()

    runtime, _ = boot(before={"EVIDENCE": limited}, clock=clock)
    job_id = await enqueue(runtime)

    waiting = await finish(runtime, job_id)
    assert (waiting.state, waiting.resume_stage) == (RunState.RETRY_WAIT, "EVIDENCE")
    clock.advance(99)
    assert not await runtime.worker.run_once()
    clock.advance(1)
    assert (await finish(runtime, job_id)).state == RunState.DONE

    waits.append(ForgeRetryableError("much later", retry_after_s=121))
    failed = await finish(runtime, await enqueue(runtime, head_sha=OTHER_SHA))
    assert (failed.state, failed.reason_code) == (RunState.FAILED, "RATE_LIMITED_LONG")


async def test_run_timeout_frozen_clock(boot):
    clock = FrozenClock()

    async def slow(ctx):
        clock.advance(16 * 60)

    runtime, spies = boot(before={"EXTRACTING": slow}, clock=clock)

    job = await finish(runtime, await enqueue(runtime))

    assert (job.state, job.reason_code) == (RunState.FAILED, "RUN_TIMEOUT")
    assert spies["EVIDENCE"].runs == []


async def test_queued_time_not_counted_in_run_timeout(boot):
    clock = FrozenClock()
    runtime, _ = boot(clock=clock)
    job_id = await enqueue(runtime)
    await runtime.killswitch.engage("wait", "operator")
    clock.advance(20 * 60)
    assert not await runtime.worker.run_once()
    await runtime.killswitch.release("go", "operator")

    assert (await finish(runtime, job_id)).state == RunState.DONE


async def test_late_event_for_old_head_superseded(boot):
    runtime, spies = boot()
    runtime.forge.pr_head = OTHER_SHA

    job = await finish(runtime, await enqueue(runtime))

    assert job.state == RunState.SUPERSEDED
    assert runtime.forge.writes == [] and spies["ACTING"].runs == []
    assert await runtime.jobs.stage_output(job.job_id, "PLANNING", PlanOutput)


async def test_newer_head_supersedes_before_any_model_call(boot):
    clock = FrozenClock()
    provider = ScriptedProvider()
    runtime, _ = boot(provider=provider, clock=clock)
    old = await enqueue(runtime)
    clock.advance(1)
    await enqueue(runtime, head_sha=OTHER_SHA)

    assert (await finish(runtime, old)).state == RunState.SUPERSEDED
    assert provider.requests == []


async def test_superseded_never_after_acting(boot):
    clock = FrozenClock()

    async def newer_head(ctx):
        clock.advance(1)
        await enqueue(runtime, head_sha=OTHER_SHA)
        runtime.forge.pr_head = OTHER_SHA

    runtime, _ = boot(before={"ACTING": newer_head}, clock=clock)

    assert (await finish(runtime, await enqueue(runtime))).state == RunState.DONE


async def test_no_second_repair_pr(boot):
    runtime, spies = boot()
    existing = "local://local/demo-repo/pull/55"
    runtime.forge.prs["contextproof/repair/pr-7-1234567"] = existing

    job = await finish(runtime, await enqueue(runtime))

    assert job.state == RunState.DONE
    writes = [name for name, _ in runtime.forge.writes]
    assert writes == ["upsert_comment", "set_status", "set_status"]
    assert spies["ACTING"].runs == []
    assert spies["REPORTING"].runs[0][0] == existing
    acted = await runtime.jobs.stage_output(job.job_id, "ACTING", ActOutput)
    assert {(o.status, o.detail, o.forge_ref) for o in acted.outcomes} == {
        ("skipped_duplicate", "EXISTING_REPAIR_PR", existing)
    }
    assert f"repair PR already open: {existing}" in summary_comment(runtime)


async def test_worker_existing_repair_pr_same_repo_only(boot):
    """AC19 through the worker: a fork or a look-alike head never counts as a repair PR."""
    forked, lookalike = "contextproof/repair/pr-7-1234567", "contextproof/repair/pr-7-evil"
    urls = ["local://attacker/pull/1", "local://local/demo-repo/pull/2"]
    runtime, spies = boot()
    runtime.forge.prs.update(zip((forked, lookalike), urls, strict=True))
    runtime.forge.pr_head_repos[forked] = "attacker/demo-repo"

    job = await finish(runtime, await enqueue(runtime))

    assert job.state == RunState.DONE
    assert [name for name, _ in runtime.forge.writes][:2] == [
        "create_repair_branch",
        "open_pull_request",
    ]
    assert spies["REPORTING"].runs[0][0] is None
    comment = summary_comment(runtime)
    assert "already open" not in comment and not any(url in comment for url in urls)


async def test_terminal_run_exports_the_trace_and_survives_export_errors(boot):
    runtime, _ = boot()
    exported = []

    async def export(run_id):
        exported.append(run_id)
        raise OSError("disk full")

    runtime.worker.export = export
    job_id = await enqueue(runtime)

    assert (await finish(runtime, job_id)).state == RunState.DONE
    assert exported == [job_id]


async def test_tampered_repair_branch_fails_the_run(boot):
    async def tampered(ctx):
        async def execute(run_id, proposal):
            return ActionOutcome(
                idempotency_key=proposal.idempotency_key, action_type=proposal.action_type,
                status="failed", detail="BRANCH_TAMPERED", forge_ref=None,
            )  # fmt: skip

        runtime.gateway.execute = execute

    runtime, spies = boot(before={"ACTING": tampered})

    job = await finish(runtime, await enqueue(runtime))

    assert (job.state, job.reason_code) == (RunState.FAILED, "BRANCH_TAMPERED")
    assert spies["REPORTING"].runs == []


async def test_stuck_read_stage_times_out_and_is_retried(boot, monkeypatch):
    monkeypatch.setitem(worker.STAGE_TIMEOUT_S, RunState.EVIDENCE, 0.01)

    async def hang(ctx):
        await asyncio.Event().wait()

    runtime, _ = boot(before={"EVIDENCE": hang})

    job = await finish(runtime, await enqueue(runtime))

    assert (job.state, job.resume_stage) == (RunState.RETRY_WAIT, "EVIDENCE")


async def test_extracting_timeout_fails_the_run_without_a_retry(boot, monkeypatch):
    assert worker.STAGE_TIMEOUT_S[RunState.EXTRACTING] == 60
    monkeypatch.setitem(worker.STAGE_TIMEOUT_S, RunState.EXTRACTING, 0.01)

    async def hang(ctx):
        await asyncio.Event().wait()

    runtime, spies = boot(before={"EXTRACTING": hang})

    job = await finish(runtime, await enqueue(runtime))

    assert (job.state, job.resume_stage) == (RunState.FAILED, None)
    assert job.reason_code == "UNEXPECTED_ERROR"
    assert len(spies["EXTRACTING"].runs) == 1 and spies["EVIDENCE"].runs == []


async def test_delivered_forge_and_trace_modules_are_wired(tmp_path, monkeypatch):
    built, exported = {}, []

    def make_forge(settings, **deps):
        built.update(deps)
        return FakeForge(make_snapshot())

    factory = SimpleNamespace(make_forge=make_forge)
    trace = SimpleNamespace(export_trace=lambda db, run_id, out: exported.append((run_id, out)))
    monkeypatch.setitem(sys.modules, wiring.FACTORY_MODULE, factory)
    monkeypatch.setitem(sys.modules, wiring.TRACE_MODULE, trace)
    runtime = wiring.build_runtime(load_settings(env(tmp_path)), provider=ScriptedProvider())
    try:
        job_id = await enqueue(runtime)
        await runtime.worker.run_once()
    finally:
        await runtime.aclose()

    assert built["egress"] is runtime.egress and built["audit"] is runtime.audit
    assert exported == [(job_id, runtime.settings.trace_dir)]


async def test_watcher_is_wired_to_the_runtime_registry(boot):
    runtime, _ = boot()
    started = asyncio.Event()

    async def hang():
        started.set()
        await asyncio.Event().wait()

    child = asyncio.create_task(runtime.inflight.run("model", hang()))
    await asyncio.wait_for(started.wait(), DEADLINE_S)
    await runtime.control.engage("cli", "operator")

    assert await runtime.watcher.poll_once() == 1
    with pytest.raises(Exception, match="cancelled"):
        await asyncio.wait_for(child, DEADLINE_S)


class FakeServer:
    """Stands for uvicorn: serves until told to exit."""

    def __init__(self) -> None:
        self.should_exit = False
        self.started = True

    async def serve(self) -> None:
        while not self.should_exit:
            await asyncio.sleep(0.01)


async def test_serve_runs_jobs_then_stops_cleanly(boot):
    runtime, _ = boot()
    job_id = await enqueue(runtime)
    server, stop = FakeServer(), asyncio.Event()
    service = asyncio.create_task(run_service(runtime, server, stop))
    async with asyncio.timeout(DEADLINE_S):
        while (await runtime.jobs.get(job_id)).state != RunState.DONE:
            await asyncio.sleep(0.01)
    stop.set()
    server.should_exit = True

    assert await asyncio.wait_for(service, DEADLINE_S) == 0
    types = [e.type for e in runtime.audit.events]
    assert types[0] == "system.started" and types[-1] == "system.stopped"


async def test_serve_stops_when_the_server_exits_by_itself(boot):
    runtime, _ = boot()
    server = FakeServer()
    server.should_exit, server.started = True, False

    assert await asyncio.wait_for(run_service(runtime, server, asyncio.Event()), DEADLINE_S) == 1


def test_serve_without_a_forge_adapter_exits_78(tmp_path, monkeypatch, capsys):
    for name, value in env(tmp_path).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(wiring, "FACTORY_MODULE", "contextproof_agent.forge.absent")

    assert main(["serve"]) == 78
    assert "CPA_MODE" in capsys.readouterr().err
