"""WP-10 gateway: checks, idempotency, grace wait, errors and the ACTING stage.

`rig` and the proposal builders are shared with the other WP-10 test files.
"""

import asyncio
import contextlib
import json
from dataclasses import dataclass

import pytest

from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import (
    ActionCancelled,
    BranchTampered,
    ForgePermanentError,
    ForgeRetryableError,
    KillSwitchEngaged,
    PolicyViolation,
    ShutdownCancelled,
)
from contextproof_agent.domain.models import (
    ActionOutcome,
    ActionProposal,
    ActionType,
    FinalVerdict,
    Label,
    PlanOutput,
    Repair,
    RepairValidation,
    Snapshot,
    Trigger,
)
from contextproof_agent.pipeline import act
from contextproof_agent.pipeline.report import SUMMARY_MARKER
from contextproof_agent.runtime.stages import RunContext
from contextproof_agent.runtime.state_machine import RunState
from contextproof_agent.runtime.wiring import Runtime, build_runtime
from contextproof_agent.store.jobs import idempotency_key, trigger_job_key
from tests.helpers.builders import SECRET, make_snapshot, make_trigger
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider

DEADLINE_S = 5
LONG_GRACE_MS = 30_000
AGENTS = "# Agents\n\n- Run tests with `scripts/test.sh`.\n- Never commit secrets.\n"
REPAIRED = AGENTS.replace("scripts/test.sh", "tools/test.sh")
STALE_LINE = 3
GITHUB_TOKEN = "ghp_" + "a" * 36


@dataclass
class Rig:
    runtime: Runtime
    forge: FakeForge
    trigger: Trigger
    run_id: str
    recorded: list | None = None  # the audit log, kept readable after the runtime closes

    async def execute(self, proposal: ActionProposal) -> ActionOutcome:
        return await self.runtime.gateway.execute(self.run_id, proposal)

    def events(self, kind: str = "action.outcome") -> list[dict]:
        logged = self.runtime.audit.events if self.recorded is None else self.recorded
        return [event.payload for event in logged if event.type == kind]

    def statuses(self) -> list[str]:
        return [payload["status"] for payload in self.events()]

    async def row(self, proposal: ActionProposal):
        return await self.runtime.actions.get(proposal.idempotency_key)

    def written(self) -> list[str]:
        return [method for method, _ in self.forge.writes]

    async def pending(self, count: int = 1) -> None:
        """Wait until the gateway has announced `count` pending actions."""
        async with asyncio.timeout(DEADLINE_S):
            while len(self.events("action.pending")) < count:
                await asyncio.sleep(0.001)


def repair_plan(ranges: dict[str, list[tuple[int, int]]], *, ok: bool = True) -> PlanOutput:
    """A PLANNING checkpoint with one repair per `(path, merge-base line range)`."""
    verdicts, validations = [], []
    for path, blocks in ranges.items():
        for first, last in blocks:
            entry = f"{path}:{first}-{last}"
            repair = Repair(
                entry_id=entry, file=path, line_start=first, line_end=last,
                original="old", repaired="new", substitutions=(),
            )  # fmt: skip
            verdicts.append(
                FinalVerdict(
                    entry_id=entry,
                    label=Label.STALE_FACT,
                    source="classifier+verifier",
                    reason_code="AGREED",
                    cited_evidence=(),
                    repair=repair,
                    needs_human_review=False,
                )
            )
            failed = () if ok else ("R6",)
            validations.append(RepairValidation(entry_id=entry, ok=ok, failed_rules=failed))
    return PlanOutput(
        final_verdicts=tuple(verdicts), validations=tuple(validations), proposals=(),
        new_file_contents={}, verified_repairs=(), effective_guard_findings=(),
    )  # fmt: skip


async def to_acting(runtime: Runtime, run_id: str, snapshot: Snapshot, plan: PlanOutput) -> None:
    """Move a queued run to ACTING with the two checkpoints the gateway reads."""
    steps = (
        (RunState.SNAPSHOTTING, None, None),
        (RunState.EXTRACTING, "SNAPSHOTTING", snapshot),
        (RunState.EVIDENCE, None, None),
        (RunState.PLANNING, None, None),
        (RunState.ACTING, "PLANNING", plan),
    )
    for state, stage, output in steps:
        await runtime.jobs.transition(run_id, state, stage=stage, output=output)


@contextlib.asynccontextmanager
async def rig(
    tmp_path, *, trigger=None, grace_ms=0, files=None, base=None, plan=None,
    snapshotted=True, env=None,
):  # fmt: skip
    trigger = trigger or make_trigger()
    files = files or {"AGENTS.md": AGENTS}
    contents = {"instruction_files_base": base or files, "instruction_files_head": files}
    snapshot = make_snapshot(trigger).model_copy(update=contents)
    plan = plan or repair_plan({path: [(STALE_LINE, STALE_LINE)] for path in files})
    forge = FakeForge(snapshot, files={(trigger.head_sha, p): t for p, t in files.items()})
    values = {
        "GITHUB_WEBHOOK_SECRET": SECRET,
        "CPA_DB_PATH": str(tmp_path / "gateway.db"),
        "CPA_ACTION_GRACE_MS": str(grace_ms),
    }
    settings = load_settings(values | (env or {}))
    runtime = build_runtime(settings, forge=forge, provider=ScriptedProvider())
    try:
        run_id, _ = await runtime.jobs.create_or_get(trigger)
        if snapshotted:
            await to_acting(runtime, run_id, snapshot, plan)
        harness = Rig(runtime, forge, trigger, run_id)
        yield harness
        harness.recorded = runtime.audit.events
    finally:
        runtime.close()


def planned(trigger: Trigger) -> str:
    return f"contextproof/repair/pr-{trigger.pr_number}-{trigger.head_sha[:7]}"


def proposal(action: ActionType, target: str, params: dict, trigger=None) -> ActionProposal:
    job = trigger_job_key(trigger or make_trigger())
    return ActionProposal(
        action_type=action, idempotency_key=idempotency_key(job, action, target), params=params
    )


def branch_proposal(trigger=None, *, files=None, scope=None, **overrides) -> ActionProposal:
    trigger = trigger or make_trigger()
    files = {"AGENTS.md": REPAIRED} if files is None else files
    if scope is None:
        scope = {path: [[STALE_LINE, STALE_LINE]] for path in files}
    params = {
        "branch": planned(trigger),
        "base_sha": trigger.head_sha,
        "files": json.dumps(files),
        "message": "docs(agents): repair 1 stale instruction entry [contextproof]",
        "scope": json.dumps(scope),
    } | overrides
    return proposal(ActionType.CREATE_REPAIR_BRANCH, str(params["branch"]), params, trigger)


def pull_proposal(trigger=None, **overrides) -> ActionProposal:
    trigger = trigger or make_trigger()
    params = {
        "head": planned(trigger),
        "base": trigger.head_ref,
        "title": "ContextProof: repair 1 stale instruction entry",
        "body": "Opened automatically by ContextProof Agent (automation).",
    } | overrides
    target = f"{params['head']}->{params['base']}"
    return proposal(ActionType.OPEN_PULL_REQUEST, target, params, trigger)


def comment_proposal(trigger=None, *, text="all good", **overrides) -> ActionProposal:
    trigger = trigger or make_trigger()
    body = f"{SUMMARY_MARKER}\n{text}\nPosted by ContextProof Agent (automation) · run `r1`\n"
    params = {"pr_number": trigger.pr_number, "marker": SUMMARY_MARKER, "body": body} | overrides
    return proposal(ActionType.UPSERT_COMMENT, f"summary:{text}", params, trigger)


def status_proposal(
    trigger=None, *, context="contextproof/memory", state="success", description="ok", **overrides
) -> ActionProposal:
    trigger = trigger or make_trigger()
    params = {
        "sha": trigger.head_sha,
        "context": context,
        "state": state,
        "description": description,
    } | overrides
    target = f"{params['context']}:{params['state']}:{params['description']}"
    return proposal(ActionType.SET_STATUS, target, params, trigger)


ALL_ACTIONS = (branch_proposal, pull_proposal, comment_proposal, status_proposal)
FULL_SEQUENCE = ["create_repair_branch", "open_pull_request", "upsert_comment", "set_status"]


async def test_allowed_repair_sequence_executes(tmp_path):
    async with rig(tmp_path) as r:
        outcomes = [await r.execute(build()) for build in ALL_ACTIONS]
        row = await r.row(branch_proposal())

    assert [outcome.status for outcome in outcomes] == ["executed"] * 4
    assert r.written() == FULL_SEQUENCE
    assert outcomes[0].forge_ref == r.forge.refs[planned(r.trigger)]
    assert outcomes[1].forge_ref == r.forge.prs[planned(r.trigger)]
    assert (outcomes[2].forge_ref, outcomes[3].forge_ref) == ("comment-1", None)
    assert (row.status, row.sent, row.job_id) == ("executed", True, r.run_id)
    assert [e["action_type"] for e in r.events("action.pending")] == FULL_SEQUENCE
    assert r.forge.writes[0][1]["files"] == {"AGENTS.md": REPAIRED}


async def test_duplicate_proposal_skipped(tmp_path):
    async with rig(tmp_path) as r:
        await r.execute(branch_proposal())
        first = await r.execute(pull_proposal())
        again = await r.execute(pull_proposal())
        row = await r.row(pull_proposal())

    assert (again.status, again.forge_ref) == ("skipped_duplicate", first.forge_ref)
    assert r.written() == ["create_repair_branch", "open_pull_request"]
    assert row.status == "executed", "a skip is never written onto the executed row"
    assert r.statuses() == ["executed", "executed", "skipped_duplicate"]


async def test_every_outcome_audited(tmp_path):
    async with rig(tmp_path) as r:
        await r.execute(status_proposal())
        await r.execute(status_proposal())
        await r.execute(status_proposal(context="ci/other"))
        r.forge.before_send["upsert_comment"] = asyncio.Event()
        call = asyncio.create_task(r.execute(comment_proposal()))
        await r.pending(2)
        await r.runtime.killswitch.engage("stop", "operator")
        with pytest.raises(KillSwitchEngaged):
            await call
        with pytest.raises(KillSwitchEngaged):
            await r.execute(status_proposal(state="error"))

    assert r.statuses()[:3] == ["executed", "skipped_duplicate", "blocked_policy"]
    assert r.statuses()[-1] == "blocked_kill_switch"
    assert len(r.statuses()) == len(r.events("action.proposed")) == 5


async def test_a_later_attempt_skips_create_once_actions(tmp_path):
    """LLD 8: branch and pull request keys do not change between attempts."""
    async with rig(tmp_path) as r:
        first = r.run_id
        created = await r.execute(branch_proposal())
        snapshot = await r.runtime.jobs.stage_output(first, "SNAPSHOTTING", Snapshot)
        plan = await r.runtime.jobs.stage_output(first, "PLANNING", PlanOutput)
        await r.runtime.jobs.transition(first, RunState.FAILED)
        r.run_id = await r.runtime.jobs.create_next_attempt(first)
        await to_acting(r.runtime, r.run_id, snapshot, plan)
        again = await r.execute(branch_proposal(files={"AGENTS.md": AGENTS}))
        pull = await r.execute(pull_proposal())
        row = await r.row(branch_proposal())

    assert (again.status, again.forge_ref) == ("skipped_duplicate", created.forge_ref)
    assert pull.status == "executed", "the branch an earlier attempt created is accepted"
    assert row.job_id == first
    assert r.written() == ["create_repair_branch", "open_pull_request"]


@pytest.mark.parametrize("build", ALL_ACTIONS)
async def test_kill_switch_blocks_before_call(tmp_path, build):
    async with rig(tmp_path) as r:
        await r.runtime.killswitch.engage("stop", "operator")
        with pytest.raises(KillSwitchEngaged) as raised:
            await r.execute(build())
        row = await r.row(build())

    # Callers may catch either name (KILL_SWITCH_DESIGN section 3).
    assert isinstance(raised.value, ActionCancelled)
    assert not isinstance(raised.value, ShutdownCancelled)
    assert r.forge.writes == []
    assert r.statuses() == ["blocked_kill_switch"]
    assert (row.status, row.sent, row.params) == ("blocked_kill_switch", False, {})


async def test_status_content_change_executes_and_cap_4(tmp_path):
    contents = [
        ("contextproof/memory", "success"),
        ("contextproof/memory", "error"),
        ("contextproof/policy-guard", "success"),
        ("contextproof/policy-guard", "error"),
    ]
    async with rig(tmp_path) as r:
        executed = [await r.execute(status_proposal(context=c, state=s)) for c, s in contents]
        repeated = await r.execute(status_proposal(context=contents[0][0], state="success"))
        fifth = await r.execute(status_proposal(state="failure"))

    assert [outcome.status for outcome in executed] == ["executed"] * 4
    assert repeated.status == "skipped_duplicate", "its own row must not count against the cap"
    assert (fifth.status, fifth.detail) == ("blocked_policy", "CAP_EXCEEDED")
    assert len(r.forge.writes) == 4


@pytest.mark.parametrize("build", [branch_proposal, pull_proposal, comment_proposal])
async def test_single_use_actions_are_capped_at_one(tmp_path, build):
    async with rig(tmp_path) as r:
        await r.execute(branch_proposal())
        if build is not branch_proposal:
            await r.execute(build())
        second = build().model_copy(update={"idempotency_key": "another-key"})
        outcome = await r.execute(second)

    assert (outcome.status, outcome.detail) == ("blocked_policy", "CAP_EXCEEDED")


@pytest.mark.parametrize(
    ("build", "overrides"),
    [
        (comment_proposal, {"pr_number": "7"}),
        (branch_proposal, {"branch": 7}),
        (branch_proposal, {"base_sha": 1}),
        (pull_proposal, {"title": 3}),
        (status_proposal, {"description": 5}),
        (status_proposal, {"state": "merged"}),
        (status_proposal, {"target_url": "https://example.invalid"}),
    ],
)
async def test_param_type_narrowing(tmp_path, build, overrides):
    async with rig(tmp_path) as r:
        outcome = await r.execute(build(**overrides))

    assert outcome.status == "blocked_policy"
    assert outcome.detail.startswith("PARAM_TYPE")
    assert r.forge.writes == []


async def test_missing_param_blocked(tmp_path):
    incomplete = status_proposal()
    params = {k: v for k, v in incomplete.params.items() if k != "sha"}
    async with rig(tmp_path) as r:
        outcome = await r.execute(incomplete.model_copy(update={"params": params}))

    assert (outcome.status, outcome.detail) == ("blocked_policy", "PARAM_TYPE: sha")


async def test_action_type_outside_the_allowlist_blocked(tmp_path):
    merge = ActionProposal.model_construct(
        action_type="merge_pull_request", idempotency_key="merge", params={}
    )
    async with rig(tmp_path) as r:
        outcome = await r.execute(merge)

    assert (outcome.status, outcome.detail) == ("blocked_policy", "ACTION_NOT_ALLOWED")
    assert r.forge.writes == []


async def test_key_reused_for_another_action_blocked(tmp_path):
    async with rig(tmp_path) as r:
        first = status_proposal()
        await r.execute(first)
        reused = comment_proposal().model_copy(update={"idempotency_key": first.idempotency_key})
        outcome = await r.execute(reused)
        row = await r.row(first)

    assert (outcome.status, outcome.detail) == ("blocked_policy", "KEY_REUSED")
    assert (row.status, row.action_type) == ("executed", ActionType.SET_STATUS)


@pytest.mark.parametrize(
    "leaking",
    [
        comment_proposal(text=f"token {GITHUB_TOKEN}"),
        pull_proposal(body=f"token {GITHUB_TOKEN}"),
        pull_proposal(title=f"secret {SECRET}"),
        status_proposal(description=f"{GITHUB_TOKEN}"),
        branch_proposal(files={"AGENTS.md": REPAIRED.replace("tools/test.sh", GITHUB_TOKEN)}),
        branch_proposal(message=f"docs: {SECRET}"),
    ],
)
async def test_outbound_secret_blocked(tmp_path, leaking):
    async with rig(tmp_path) as r:
        outcome = await r.execute(leaking)
        row = await r.row(leaking)

    assert outcome.status == "blocked_policy"
    assert outcome.detail.startswith("OUTBOUND_SECRET")
    assert r.forge.writes == []
    for recorded in (outcome.detail, json.dumps(row.params), json.dumps(r.events())):
        assert GITHUB_TOKEN not in recorded and SECRET not in recorded


async def test_branch_tampered_detected(tmp_path):
    async with rig(tmp_path) as r:
        await r.execute(branch_proposal())
        r.forge.refs[planned(r.trigger)] = "f" * 40
        outcome = await r.execute(pull_proposal())
        row = await r.row(pull_proposal())

    assert (outcome.status, outcome.detail) == ("failed", "BRANCH_TAMPERED")
    assert (row.status, row.sent) == ("failed", False)
    assert r.written() == ["create_repair_branch"]
    assert r.forge.prs == {}


async def test_open_pr_without_a_recorded_branch_blocked(tmp_path):
    async with rig(tmp_path) as r:
        r.forge.refs[planned(r.trigger)] = "f" * 40  # someone else's branch
        outcome = await r.execute(pull_proposal())

    assert (outcome.status, outcome.detail) == ("blocked_policy", "NO_REPAIR_BRANCH")
    assert r.forge.writes == []


@pytest.mark.parametrize(
    "error",
    [
        ForgeRetryableError("busy", status=502),
        ForgePermanentError("refused", status=422),
        RuntimeError("adapter bug"),
    ],
)
async def test_forge_error_recorded_then_raised(tmp_path, error):
    async def fail(*args) -> None:
        raise error

    async with rig(tmp_path) as r:
        r.forge.set_status = fail
        with pytest.raises(type(error)):
            await r.execute(status_proposal())
        row = await r.row(status_proposal())

    code = getattr(error, "code", "RuntimeError")
    assert (row.status, row.sent) == ("failed", True)
    assert row.detail.startswith(code) and "refused" not in row.detail
    assert r.statuses() == ["failed"]


async def test_grace_wait_cancel_records_cancelled(tmp_path):
    async with rig(tmp_path, grace_ms=LONG_GRACE_MS) as r:
        call = asyncio.create_task(r.execute(status_proposal()))
        await r.pending()
        await r.runtime.killswitch.engage("stop", "operator")
        with pytest.raises(KillSwitchEngaged):
            await asyncio.wait_for(call, DEADLINE_S)
        row = await r.row(status_proposal())

    assert (row.status, row.sent) == ("cancelled", False)
    assert r.forge.writes == []
    assert r.statuses() == ["cancelled"]


async def test_kill_from_another_process_caught_by_recheck(tmp_path):
    async with rig(tmp_path, grace_ms=200) as r:
        call = asyncio.create_task(r.execute(status_proposal()))
        await r.pending()
        await r.runtime.control.engage("cli", "operator")  # no cancel_all, no watcher
        with pytest.raises(KillSwitchEngaged):
            await asyncio.wait_for(call, DEADLINE_S)

    assert r.forge.writes == []
    assert r.statuses() == ["cancelled"]


async def test_shutdown_during_grace_records_cancelled(tmp_path):
    async with rig(tmp_path, grace_ms=LONG_GRACE_MS) as r:
        call = asyncio.create_task(r.execute(status_proposal()))
        await r.pending()
        r.runtime.inflight.cancel_all_for_shutdown()
        with pytest.raises(ShutdownCancelled):
            await asyncio.wait_for(call, DEADLINE_S)
        with pytest.raises(ShutdownCancelled):  # refused before it is ever registered
            await r.execute(comment_proposal())

    assert r.forge.writes == []
    assert r.statuses() == ["cancelled", "cancelled"]


async def test_unknown_run_refused(tmp_path):
    async with rig(tmp_path) as r:
        with pytest.raises(PolicyViolation, match="unknown run"):
            await r.runtime.gateway.execute("run_missing", status_proposal())

    assert r.forge.writes == []


def acting_context(r: Rig, *proposals: ActionProposal, existing: str | None = None) -> RunContext:
    plan = PlanOutput(
        final_verdicts=(), validations=(), proposals=proposals, new_file_contents={},
        verified_repairs=(), effective_guard_findings=(),
    )  # fmt: skip
    job_context = RunContext(
        run_id=r.run_id, attempt_no=1, trigger=r.trigger, settings=r.runtime.settings,
        forge=r.forge, classifier=ScriptedProvider(), verifier=ScriptedProvider(),
        gateway=r.runtime.gateway, inflight=r.runtime.inflight, audit=r.runtime.audit,
        verifier_independent=True, existing_repair_pr=existing,
    )  # fmt: skip
    job_context.outputs["PLANNING"] = plan
    return job_context


async def test_acting_executes_proposals_in_order(tmp_path):
    async with rig(tmp_path) as r:
        output = await act.run(acting_context(r, branch_proposal(), pull_proposal()))

    assert [outcome.status for outcome in output.outcomes] == ["executed", "executed"]
    assert r.written() == ["create_repair_branch", "open_pull_request"]


@pytest.mark.parametrize("found_by", ["context", "forge"])
async def test_acting_skips_when_a_repair_pr_is_open(tmp_path, found_by):
    url = "local://local/demo-repo/pull/55"
    async with rig(tmp_path) as r:
        if found_by == "forge":
            r.forge.prs["contextproof/repair/pr-7-0123abc"] = url
        existing = url if found_by == "context" else None
        context = acting_context(r, branch_proposal(), pull_proposal(), existing=existing)
        output = await act.run(context)

    assert [(o.status, o.detail, o.forge_ref) for o in output.outcomes] == [
        ("skipped_duplicate", "EXISTING_REPAIR_PR", url)
    ] * 2
    assert r.forge.writes == []
    assert r.statuses() == ["skipped_duplicate"] * 2


async def test_acting_ignores_another_pr_numbers_repair_branch(tmp_path):
    async with rig(tmp_path) as r:
        r.forge.prs["contextproof/repair/pr-70-0123abc"] = "local://other"
        output = await act.run(acting_context(r, branch_proposal()))

    assert [outcome.status for outcome in output.outcomes] == ["executed"]


async def test_existing_repair_pr_ignores_fork_and_lookalike_heads(tmp_path):
    """AC19: neither a fork nor a look-alike branch can suppress the repair."""
    forked, lookalike = "contextproof/repair/pr-7-1234567", "contextproof/repair/pr-7-evil"
    urls = ["local://attacker/pull/1", "local://local/demo-repo/pull/2"]
    async with rig(tmp_path) as r:
        r.forge.prs.update(zip((forked, lookalike), urls, strict=True))
        r.forge.pr_head_repos[forked] = "attacker/demo-repo"
        output = await act.run(acting_context(r, branch_proposal(), pull_proposal()))

    assert [outcome.status for outcome in output.outcomes] == ["executed", "executed"]
    assert r.written() == ["create_repair_branch", "open_pull_request"]
    recorded = json.dumps([outcome.model_dump(mode="json") for outcome in output.outcomes])
    recorded += json.dumps(r.events())
    assert not any(url in recorded for url in urls), "the comment is built from these outcomes"


async def test_acting_ends_the_run_on_a_tampered_branch(tmp_path):
    async with rig(tmp_path) as r:
        await r.execute(branch_proposal())
        r.forge.refs[planned(r.trigger)] = "f" * 40
        with pytest.raises(BranchTampered):
            await act.run(acting_context(r, pull_proposal()))

    assert r.forge.prs == {}
