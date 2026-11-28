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
    Repair,
    RepairValidation,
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


def _stub_repair(extract: ExtractOutput, verdict: FinalVerdict) -> FinalVerdict:
    """A repair that changes nothing, so that the gateway has planned line ranges (WP-06 builds
    real ones)."""
    if verdict.label != Label.STALE_FACT:
        return verdict
    entry = next(e for e in extract.base_entries if e.entry_id == verdict.entry_id)
    repair = Repair(
        entry_id=entry.entry_id, file=entry.file, line_start=entry.line_start,
        line_end=entry.line_end, original=entry.text, repaired=entry.text, substitutions=(),
    )  # fmt: skip
    return verdict.model_copy(update={"repair": repair})


async def _repair_proposals(
    ctx: RunContext, view: ReportInput, files: dict[str, str]
) -> tuple[ActionProposal, ...]:
    trigger = ctx.trigger
    branch = f"contextproof/repair/pr-{trigger.pr_number}-{trigger.head_sha[:7]}"
    repairs = [v.repair for v in view.verdicts if v.repair]
    scope = {
        path: [[r.line_start, r.line_end] for r in repairs if r.file == path] for path in files
    }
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
    verdicts = tuple(_stub_repair(extract, verdict) for verdict in verdicts)
    stale = {v.entry_id for v in verdicts if v.label == Label.STALE_FACT}
    head = ctx.output("SNAPSHOTTING", Snapshot).instruction_files_head
    files = {e.file: head[e.file] for e in extract.base_entries if e.entry_id in stale}
    proposals: tuple[ActionProposal, ...] = ()
    if files and not ctx.trigger.is_fork:
        proposals = await _repair_proposals(ctx, await _view(ctx, verdicts), files)
    return PlanOutput(
        final_verdicts=verdicts,
        validations=tuple(
            RepairValidation(entry_id=v.entry_id, ok=True, failed_rules=())
            for v in verdicts
            if v.repair
        ),
        proposals=proposals,
        new_file_contents=files if proposals else {},
        verified_repairs=(),
        effective_guard_findings=extract.guard_findings,
    )
