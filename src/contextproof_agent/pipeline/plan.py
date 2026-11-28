"""PLANNING. WP-01 stub: proposes a fake repair that leaves file content unchanged; owner WP-06."""

import json

from contextproof_agent.domain.models import (
    ActionProposal,
    ActionType,
    ClassifyStageOutput,
    EvidenceBundle,
    ExtractOutput,
    FinalVerdict,
    Label,
    PlanOutput,
    Snapshot,
    VerifyStageOutput,
)
from contextproof_agent.pipeline.fusion import fuse
from contextproof_agent.pipeline.report import ReportInput, compose_repair_pr
from contextproof_agent.runtime.stages import RunContext
from contextproof_agent.store.jobs import idempotency_key, trigger_job_key

name = "PLANNING"


def _proposal(ctx: RunContext, action: ActionType, target: str, params: dict) -> ActionProposal:
    trigger = ctx.trigger
    key = trigger_job_key(trigger)
    return ActionProposal(
        action_type=action, idempotency_key=idempotency_key(key, action, target), params=params
    )


async def _repair_proposals(
    ctx: RunContext, view: ReportInput, files: dict[str, str]
) -> tuple[ActionProposal, ...]:
    trigger = ctx.trigger
    branch = f"contextproof/repair/pr-{trigger.pr_number}-{trigger.head_sha[:7]}"
    scope = {path: [[1, max(1, len(text.splitlines()))]] for path, text in files.items()}
    title, body = compose_repair_pr(view)
    commit = {
        "branch": branch,
        "base_sha": trigger.head_sha,
        "files": json.dumps(files, sort_keys=True),
        "message": "docs(agents): [skeleton] fake repair [contextproof]",
        "scope": json.dumps(scope, sort_keys=True),
    }
    pull = {"head": branch, "base": trigger.head_ref, "title": title, "body": body}
    return (
        _proposal(ctx, ActionType.CREATE_REPAIR_BRANCH, branch, commit),
        _proposal(ctx, ActionType.OPEN_PULL_REQUEST, f"{branch}->{trigger.head_ref}", pull),
    )


async def _view(ctx: RunContext, verdicts: tuple[FinalVerdict, ...]) -> ReportInput:
    extract = ctx.output("EXTRACTING", ExtractOutput)
    return ReportInput(
        run_id=ctx.run_id, attempt_no=ctx.attempt_no, trigger=ctx.trigger,
        entries=extract.base_entries, verdicts=verdicts, evidence=(), outcomes=(),
        guard=extract.guard_findings, policy=extract.policy, notes=(),
        anchor=await ctx.audit.anchor(ctx.run_id), models=(), cost_usd=ctx.cost_usd,
    )  # fmt: skip


async def run(ctx: RunContext) -> PlanOutput:
    extract = ctx.output("EXTRACTING", ExtractOutput)
    verdicts = fuse(
        extract,
        ctx.output("EVIDENCE", EvidenceBundle),
        ctx.output("CLASSIFYING", ClassifyStageOutput),
        ctx.output("VERIFYING", VerifyStageOutput),
    )
    stale = {v.entry_id for v in verdicts if v.label == Label.STALE_FACT}
    head = ctx.output("SNAPSHOTTING", Snapshot).instruction_files_head
    files = {e.file: head[e.file] for e in extract.base_entries if e.entry_id in stale}
    proposals: tuple[ActionProposal, ...] = ()
    if files and not ctx.trigger.is_fork:
        proposals = await _repair_proposals(ctx, await _view(ctx, verdicts), files)
    return PlanOutput(
        final_verdicts=verdicts,
        validations=(),
        proposals=proposals,
        new_file_contents=files if proposals else {},
        verified_repairs=(),
        effective_guard_findings=extract.guard_findings,
    )
