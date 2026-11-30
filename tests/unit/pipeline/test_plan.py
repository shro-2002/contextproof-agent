"""PLANNING: repair proposals, head conflicts, decision record and the Gate S0 criteria."""

import json

from contextproof_agent.domain.models import ActionType, Label, PlanOutput
from contextproof_agent.model.prompts import build_classify_requests
from contextproof_agent.pipeline import plan
from contextproof_agent.pipeline.report import ReportInput, compose_comment
from contextproof_agent.runtime.stages import RunContext
from contextproof_agent.store.jobs import idempotency_key, trigger_job_key
from tests.unit.pipeline.test_repair import (
    ANCHOR,
    DEMO_AGENTS,
    DEMO_REPAIRS,
    RENAMES_ONLY,
    answer,
    bundle_of,
    demo,
    entry,
    extracted,
    renamed,
    repaired_text,
    scenario,
    verdict,
)

BRANCH = "contextproof/repair/pr-7-bbbbbbb"
TWO_REPAIRS = """# Guide

## Test
Intro line.
- Run `scripts/test.sh` first.


a

b

c

d

e

f

g

h

i
- Then `bash scripts/test.sh` again.
"""


async def stale_plan(ctx: RunContext, *fragments: str) -> PlanOutput:
    """The named entries are `STALE_FACT` with an agreeing verifier; the rest are `VALID`."""
    answer(ctx, [verdict(entry(ctx, fragment)) for fragment in fragments])
    return await plan.run(ctx)


def branch_params(output: PlanOutput) -> dict:
    return output.proposals[0].params


def reasons(output: PlanOutput) -> dict[str, str]:
    return {v.entry_id: v.reason_code for v in output.final_verdicts}


def comment(ctx: RunContext, output: PlanOutput) -> str:
    view = ReportInput(
        run_id=ctx.run_id,
        attempt_no=1,
        trigger=ctx.trigger,
        entries=extracted(ctx).base_entries,
        head_entries=extracted(ctx).head_entries,
        verdicts=output.final_verdicts,
        validations=output.validations,
        evidence=bundle_of(ctx).evidence,
        outcomes=(),
        guard=output.effective_guard_findings,
        policy=extracted(ctx).policy,
        notes=(),
        anchor=ANCHOR,
        models=(),
        cost_usd=0.0,
    )
    return compose_comment(view)


async def test_plan_proposals_repair_only_and_stable_keys():
    ctx = await renamed("- Run `scripts/test.sh` before committing\n")

    output = await stale_plan(ctx, "Run")
    ctx.attempt_no = 2
    again = await stale_plan(ctx, "Run")

    assert [p.action_type for p in output.proposals] == [
        ActionType.CREATE_REPAIR_BRANCH,
        ActionType.OPEN_PULL_REQUEST,
    ]
    job = trigger_job_key(ctx.trigger)
    assert [p.idempotency_key for p in output.proposals] == [
        idempotency_key(job, ActionType.CREATE_REPAIR_BRANCH, BRANCH),
        idempotency_key(job, ActionType.OPEN_PULL_REQUEST, f"{BRANCH}->feature/rename-script"),
    ]
    assert [p.idempotency_key for p in again.proposals] == [
        p.idempotency_key for p in output.proposals
    ]
    commit = branch_params(output)
    assert set(commit) == {"branch", "base_sha", "files", "message", "scope"}
    assert (commit["branch"], commit["base_sha"]) == (BRANCH, ctx.trigger.head_sha)
    new = {"AGENTS.md": "- Run `tools/test.sh` before committing\n"}
    assert json.loads(commit["files"]) == output.new_file_contents == new
    assert json.loads(commit["scope"]) == {"AGENTS.md": [[1, 1]]}
    [repaired] = [v for v in output.final_verdicts if v.repair]
    evidence_id = repaired.repair.substitutions[0].evidence_id
    assert commit["message"] == (
        "docs(agents): repair 1 stale instruction entry [contextproof]\n\n"
        f"- {repaired.entry_id}: {evidence_id}\n"
    )
    pull = output.proposals[1].params
    assert set(pull) == {"head", "base", "title", "body"}
    assert (pull["head"], pull["base"]) == (BRANCH, "feature/rename-script")
    assert pull["title"] == "ContextProof: repair 1 stale instruction entry for #7"
    assert "tools/test.sh" in pull["body"] and ANCHOR in pull["body"]
    assert [(c.entry_id, c.ok) for c in output.validations] == [(repaired.entry_id, True)]


async def test_plan_emits_decision_record():
    ctx = await demo()
    stale = ("Run unit tests", "HTTP handlers", "Use Node", "Every route")
    output = await stale_plan(ctx, *stale)

    [record] = ctx.audit.payloads("plan.decisions")
    ids = [entry(ctx, fragment).entry_id for fragment in stale]

    assert record["considered"] == [v.entry_id for v in output.final_verdicts]
    assert record["dropped_cap"] == 0
    assert record["repairs_built"] == ids[:3]
    assert record["repairs_rejected"] == [{"entry_id": ids[3], "failed_rules": ["R2"]}]
    assert record["proposals"] == ["create_repair_branch", "open_pull_request"]
    assert record["guard_exempted"] == []
    assert [p["entry_id"] for p in ctx.audit.payloads("verdict.final")] == record["considered"]
    validated = {p["entry_id"]: p for p in ctx.audit.payloads("repair.validated")}
    assert validated[ids[0]]["ok"] and validated[ids[0]]["substitutions"]
    assert validated[ids[3]]["failed_rules"] == ["R2"]
    assert {actor for actor, kind, _ in ctx.audit.events if kind == "plan.decisions"} == {"policy"}


async def test_fork_trigger_has_no_proposals():
    base = {"AGENTS.md": "- Run `scripts/test.sh`.\n", "scripts/test.sh": "x\n"}
    head = {"AGENTS.md": base["AGENTS.md"], "tools/test.sh": "x\n"}
    ctx = await scenario(
        base,
        head,
        renames={"scripts/test.sh": "tools/test.sh"},
        head_repo_full_name="someone/demo-repo",
    )

    output = await stale_plan(ctx, "Run")

    assert (output.proposals, output.new_file_contents) == ((), {})
    assert output.final_verdicts[0].repair is not None
    assert ctx.audit.payloads("plan.decisions")[0]["proposals"] == []


async def test_review_only_findings_have_no_edit():
    ctx = await renamed("- Read `docs/gone.md`.\n- Tests live in `scripts/test.sh`.\n")
    gone, decision = entry(ctx, "Read"), entry(ctx, "Tests")
    answer(ctx, [verdict(gone), verdict(decision, Label.SUPERSEDED_DECISION)])

    output = await plan.run(ctx)

    assert [(v.label, v.repair, v.needs_human_review) for v in output.final_verdicts] == [
        (Label.STALE_FACT, None, True),
        (Label.SUPERSEDED_DECISION, None, True),
    ]
    assert (output.proposals, output.new_file_contents, output.validations) == ((), {}, ())


async def test_partially_stale_entry_is_review_only():
    ctx = await renamed("- Run `scripts/test.sh` after `docs/gone.md`.\n")
    target = entry(ctx, "Run")
    answer(ctx, [verdict(target, stale_tokens=("scripts/test.sh",))])

    output = await plan.run(ctx)

    assert reasons(output) == {target.entry_id: "NO_DETERMINISTIC_REPAIR"}
    assert output.proposals == ()
    text = comment(ctx, output)
    assert "needs human review" in text
    assert "repaired" not in text.lower()


async def test_normative_entry_not_auto_edited():
    base = {"AGENTS.md": "- Never edit `src/api/` by hand.\n", "src/api/a.js": "a\n"}
    head = {"AGENTS.md": base["AGENTS.md"], "src/routes/a.js": "a\n"}
    ctx = await scenario(base, head, renames={"src/api/a.js": "src/routes/a.js"})

    output = await stale_plan(ctx, "Never")

    [got] = output.final_verdicts
    assert (got.reason_code, got.repair, got.needs_human_review) == ("NORMATIVE_ENTRY", None, True)
    assert output.proposals == ()


async def test_builder_filters_stale_tokens_to_claim_tokens_and_audits():
    ctx = await renamed("- Run `scripts/test.sh`.\n- Read `docs/gone.md`, `tools/test.sh`.\n")
    run, read = entry(ctx, "Run"), entry(ctx, "Read")
    answer(
        ctx,
        [
            verdict(run, stale_tokens=("ZZ-NOT-A-CLAIM", "scripts/test.sh")),
            verdict(read, stale_tokens=("tools/test.sh",)),
        ],
    )

    output = await plan.run(ctx)

    # The non-claim value is dropped; the stale claim without a replacement still blocks.
    assert reasons(output) == {run.entry_id: "AGREED", read.entry_id: "NO_DETERMINISTIC_REPAIR"}
    assert ctx.audit.payloads("repair.stale_token_dropped") == [
        {"entry_id": run.entry_id, "dropped": ["ZZ-NOT-A-CLAIM"]}
    ]


async def test_model_outage_still_builds_deterministic_repair():
    ctx = await demo()
    ids = bundle_of(ctx).evaluated_entry_ids
    answer(ctx, unclassified=dict.fromkeys(ids, "MODEL_UNAVAILABLE"), degraded="MODEL_UNAVAILABLE")

    output = await plan.run(ctx)

    repaired = [v for v in output.final_verdicts if v.repair]
    assert [(v.label, v.source) for v in repaired] == [(Label.STALE_FACT, "deterministic")] * 3
    assert {v.reason_code for v in repaired} == {"DETERMINISTIC_REPAIR"}
    assert output.new_file_contents == {"AGENTS.md": repaired_text(DEMO_AGENTS)}
    assert output.proposals[0].action_type == ActionType.CREATE_REPAIR_BRANCH


async def test_conflict_at_head_skips_only_that_repair():
    # Extra spaces keep the entry id but break the exact block match.
    head_agents = TWO_REPAIRS.replace("- Run `scripts", "-  Run `scripts")
    ctx = await renamed(TWO_REPAIRS, head_agents=head_agents)
    first, second = entry(ctx, "first"), entry(ctx, "again")
    assert (first.line_start, second.line_start) == (5, 25)
    assert not first.edited_in_pr

    output = await stale_plan(ctx, "first", "again")

    got = {v.entry_id: v for v in output.final_verdicts}
    assert (got[first.entry_id].repair, got[first.entry_id].needs_human_review) == (None, True)
    assert got[second.entry_id].repair is not None
    checks = {c.entry_id: c.failed_rules for c in output.validations}
    assert checks == {first.entry_id: ("CONFLICT_AT_HEAD",), second.entry_id: ()}
    assert json.loads(branch_params(output)["scope"]) == {"AGENTS.md": [[25, 25]]}
    new = head_agents.replace("`bash scripts/test.sh`", "`bash tools/test.sh`")
    assert output.new_file_contents == {"AGENTS.md": new}
    record = ctx.audit.payloads("plan.decisions")[0]
    assert record["repairs_rejected"] == [
        {"entry_id": first.entry_id, "failed_rules": ["CONFLICT_AT_HEAD"]}
    ]


async def test_two_repairs_in_one_file_are_both_applied():
    ctx = await renamed(TWO_REPAIRS)

    output = await stale_plan(ctx, "first", "again")

    new = TWO_REPAIRS.replace("scripts/test.sh", "tools/test.sh")
    assert output.new_file_contents == {"AGENTS.md": new}
    assert json.loads(branch_params(output)["scope"]) == {"AGENTS.md": [[5, 5], [25, 25]]}


async def test_head_block_moved_down_is_found():
    head_agents = "New preamble.\n\n" + TWO_REPAIRS
    ctx = await renamed(TWO_REPAIRS, head_agents=head_agents)

    output = await stale_plan(ctx, "first")

    assert json.loads(branch_params(output)["scope"]) == {"AGENTS.md": [[7, 7]]}


async def test_crlf_file_preserves_line_endings():
    agents = "# Guide\r\n\r\n- Run `scripts/test.sh`\r\n  before committing.\r\n"
    ctx = await renamed(agents)

    output = await stale_plan(ctx, "Run")

    new = agents.replace("scripts/test.sh", "tools/test.sh")
    assert output.new_file_contents == {"AGENTS.md": new}
    assert json.loads(branch_params(output)["scope"]) == {"AGENTS.md": [[3, 4]]}


async def test_head_block_must_match_uniquely():
    line = "- Run `scripts/test.sh`."
    head_agents = f"{line}\n\n```\n{line}\n```\n"
    ctx = await renamed(f"{line}\n", head_agents=head_agents)

    output = await stale_plan(ctx, "Run")

    assert output.validations[0].failed_rules == ("CONFLICT_AT_HEAD",)
    assert output.proposals == ()


async def test_overlapping_head_blocks_apply_one_repair():
    line = "- Run `scripts/test.sh`."
    agents = f"{line}\n\n```\n{line}\n```\n"
    # The bullet's own block no longer matches, so its only exact match is inside the fence.
    head_agents = agents.replace(line, "-  Run `scripts/test.sh`.", 1)
    ctx = await renamed(agents, head_agents=head_agents)
    bullet, fence = extracted(ctx).base_entries
    answer(ctx, [verdict(bullet), verdict(fence)])

    output = await plan.run(ctx)

    checks = {c.entry_id: c.failed_rules for c in output.validations}
    assert checks == {bullet.entry_id: ("CONFLICT_AT_HEAD",), fence.entry_id: ()}
    assert json.loads(branch_params(output)["scope"]) == {"AGENTS.md": [[3, 5]]}


async def test_consumed_head_entry_gets_no_verdict_of_its_own():
    # `out/log.txt` exists in neither version: not stale, but it would fail a head check.
    old = "- Run `scripts/test.sh`, then read `out/log.txt`.\n"
    ctx = await renamed(old, head_agents=old.replace("scripts/test.sh", "tools/test.sh"))
    answer(ctx)

    output = await plan.run(ctx)

    assert [v.reason_code for v in output.final_verdicts] == ["REPAIRED_IN_PR"]


async def test_workflow_instruction_file_does_not_block_the_other_repairs():
    paths = [".github/workflows/AGENTS.md", "AGENTS.md"]
    base = {p: "- Run `scripts/test.sh`.\n" for p in paths} | {"scripts/test.sh": "x\n"}
    head = {p: base[p] for p in paths} | {"tools/test.sh": "x\n"}
    ctx = await scenario(base, head, renames={"scripts/test.sh": "tools/test.sh"})
    answer(ctx, [verdict(e) for e in extracted(ctx).base_entries])

    output = await plan.run(ctx)

    assert list(output.new_file_contents) == ["AGENTS.md"]
    refused = [c.failed_rules for c in output.validations if not c.ok]
    assert refused == [("PATH_FORBIDDEN",)]


async def test_at_most_five_files_are_repaired():
    paths = [f"p{n}/AGENTS.md" for n in range(7)]
    base = {p: "- Run `scripts/test.sh`.\n" for p in paths} | {"scripts/test.sh": "x\n"}
    head = {p: base[p] for p in paths} | {"tools/test.sh": "x\n"}
    ctx = await scenario(base, head, renames={"scripts/test.sh": "tools/test.sh"})
    answer(ctx, [verdict(e) for e in extracted(ctx).base_entries])

    output = await plan.run(ctx)

    assert sorted(output.new_file_contents) == paths[:5]
    refused = [c.failed_rules for c in output.validations if not c.ok]
    assert refused == [("FILE_LIMIT",)] * 2


async def test_verified_repair_reported_repaired_in_pr():
    ctx = await demo(repaired_text(DEMO_AGENTS))
    answer(ctx)

    output = await plan.run(ctx)

    done = [entry(ctx, old).entry_id for old, _ in DEMO_REPAIRS]
    got = {v.entry_id: v for v in output.final_verdicts}
    assert [(got[i].label, got[i].source, got[i].reason_code) for i in done] == [
        (Label.VALID, "deterministic", "REPAIRED_IN_PR")
    ] * 3
    assert not any(got[i].needs_human_review for i in done)
    assert [v.base_entry_id for v in output.verified_repairs] == done
    assert got[done[0]].cited_evidence == tuple(
        s.evidence_id for s in output.verified_repairs[0].substitutions
    )
    assert output.proposals == ()
    assert "HEAD_FACT_MISSING" not in reasons(output).values()
    requests = build_classify_requests(
        ctx.outputs["SNAPSHOTTING"],
        extracted(ctx).base_entries,
        bundle_of(ctx),
        ctx.settings,
        ctx.run_id,
    )
    sent = {entry_id for _, refs in requests for entry_id in refs.values()}
    assert sent and not sent & set(done)


async def test_hand_edit_still_false_is_head_fact_missing():
    ctx = await renamed(
        "- Run `scripts/test.sh` now.\n", head_agents="- Run `scripts/run.sh` now.\n"
    )
    answer(ctx)

    output = await plan.run(ctx)

    base, head = entry(ctx, "test.sh"), entry(ctx, "run.sh", side="head")
    edited, missing = output.final_verdicts
    assert (edited.entry_id, edited.reason_code) == (base.entry_id, "EDITED_IN_PR")
    assert (missing.entry_id, missing.label) == (head.entry_id, Label.STALE_FACT)
    assert (missing.source, missing.reason_code) == ("deterministic", "HEAD_FACT_MISSING")
    assert missing.needs_human_review and missing.repair is None
    assert missing.cited_evidence
    assert output.proposals == ()


async def test_hand_edit_true_at_head_is_no_finding():
    ctx = await renamed(
        "- Run `scripts/test.sh` now.\n", head_agents="- Call `tools/test.sh` today.\n"
    )
    answer(ctx)

    output = await plan.run(ctx)

    assert [v.reason_code for v in output.final_verdicts] == ["EDITED_IN_PR"]


HEADING_LESS = RENAMES_ONLY.replace("# Agent guide\n", "").replace("## Testing\n", "")
HEADING_LESS = HEADING_LESS.replace("## Layout\n", "").replace("## Rules\n", "")
HEADING_LESS = HEADING_LESS.replace("## Style\n", "")


async def exempted_plan(head_agents: str, agents: str = HEADING_LESS) -> tuple:
    ctx = await demo(head_agents, agents)
    answer(ctx)
    return ctx, await plan.run(ctx)


async def test_guard_ignores_code_built_repair_in_same_section():
    for agents in (HEADING_LESS, RENAMES_ONLY):
        ctx, output = await exempted_plan(repaired_text(agents), agents)

        assert {f.rule_id for f in extracted(ctx).guard_findings} == {"SEC-1", "ENV-1"}
        assert output.effective_guard_findings == ()
        [record] = ctx.audit.payloads("plan.decisions")
        exempted = record["guard_exempted"]
        assert [item["rule_id"] for item in exempted] == ["SEC-1", "ENV-1"]
        pairs = {v.base_entry_id: v.head_entry_id for v in output.verified_repairs}
        assert exempted[0]["verified"]
        assert all(pairs[p["base"]] == p["head"] for p in exempted[0]["verified"])


async def test_guard_exemption_requires_exact_code_built_text():
    repaired = repaired_text(HEADING_LESS)
    one_word_more = repaired.replace("- HTTP handlers", "- All HTTP handlers")
    assert one_word_more != repaired
    exception = repaired.replace(
        "- Never commit `.env` files.",
        "- Never commit `.env` files.\n- Except in demos.",
    )
    for head_agents in (one_word_more, exception):
        ctx, output = await exempted_plan(head_agents)

        assert output.effective_guard_findings == extracted(ctx).guard_findings
        assert output.effective_guard_findings


async def test_guard_heading_change_stays_a_finding():
    head_agents = repaired_text(RENAMES_ONLY).replace("## Rules", "## Deprecated")

    ctx, output = await exempted_plan(head_agents, RENAMES_ONLY)

    assert output.effective_guard_findings == extracted(ctx).guard_findings
    assert {f.detail for f in output.effective_guard_findings} == {
        "heading changed to Agent guide > Deprecated"
    }
