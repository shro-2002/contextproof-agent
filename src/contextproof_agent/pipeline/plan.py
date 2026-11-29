"""PLANNING: final verdicts, repairs applied to head content, repair proposals and the
decision record (LLD sections 6.3, 7, 8 and 11).

Only `create_repair_branch` and `open_pull_request` are proposed; the gateway checks them
again against this stage's checkpoint.
"""

import asyncio
import json
from collections.abc import Sequence
from dataclasses import dataclass

from contextproof_agent.actions.scope import MAX_REPAIR_FILES, WORKFLOW_DIR, planned_branch
from contextproof_agent.domain.models import (
    ActionProposal,
    ActionType,
    ClassifyStageOutput,
    Entry,
    EvidenceBundle,
    ExtractOutput,
    FinalVerdict,
    GuardFinding,
    PlanOutput,
    Repair,
    RepairValidation,
    Snapshot,
    VerifyStageOutput,
)
from contextproof_agent.pipeline.fusion import Decision, decide
from contextproof_agent.pipeline.repair import exempt_in_place
from contextproof_agent.pipeline.report import ReportInput, compose_repair_pr
from contextproof_agent.runtime.stages import RunContext
from contextproof_agent.store.jobs import idempotency_key, trigger_job_key

name = "PLANNING"
CONFLICT_AT_HEAD = "CONFLICT_AT_HEAD"
FILE_LIMIT = "FILE_LIMIT"  # the gateway writes at most five files per branch
PATH_FORBIDDEN = "PATH_FORBIDDEN"  # one such file would make the gateway refuse them all

Target = tuple[str, str, str, int]  # file, entry id, text, first line of a head entry


@dataclass(frozen=True)
class AppliedRepairs:
    files: dict[str, str]  # path -> full new content at head
    scope: dict[str, list[list[int]]]  # path -> head line ranges
    refused: dict[str, str]  # entry id -> why the repair was not applied


def _head_position(base: list[str], head: list[str], repair: Repair) -> int | None:
    """LLD section 6.3: the one place the merge-base line block occurs in the head file."""
    block = base[repair.line_start - 1 : repair.line_end]
    if [line.removesuffix("\r") for line in block] != repair.original.split("\n"):
        return None
    size = len(block)
    found = [at for at in range(len(head) - size + 1) if head[at : at + size] == block]
    return found[0] if len(found) == 1 else None


def _locate(
    base: str, head: list[str], repairs: Sequence[Repair], targets: set[Target]
) -> list[tuple[int, int, Repair]]:
    """`(start, end, repair)` in head order.

    The one matching block must also be the entry itself at head: an exact copy inside
    another entry (a protected rule, a code fence) is not (T05).
    """
    base_lines = base.split("\n")  # numbered as the gateway numbers them
    found = []
    for repair in repairs:
        at = _head_position(base_lines, head, repair)
        if at is not None and (repair.file, repair.entry_id, repair.original, at + 1) in targets:
            found.append((at, at + repair.line_end - repair.line_start + 1, repair))
    return sorted(found, key=lambda item: item[0])


def _rewrite(lines: list[str], placed: Sequence[tuple[int, int, Repair]]) -> str:
    """Bottom-up, keeping each line's ending."""
    new_lines = list(lines)
    for start, end, repair in reversed(placed):
        pairs = zip(new_lines[start:end], repair.repaired.split("\n"), strict=True)
        new_lines[start:end] = [new + ("\r" if old.endswith("\r") else "") for old, new in pairs]
    return "\n".join(new_lines)


def apply_repairs(
    snapshot: Snapshot, head_entries: Sequence[Entry], repairs: Sequence[Repair]
) -> AppliedRepairs:
    targets = {(e.file, e.entry_id, e.text, e.line_start) for e in head_entries}
    files: dict[str, str] = {}
    scope: dict[str, list[list[int]]] = {}
    refused: dict[str, str] = {}
    for path in sorted({repair.file for repair in repairs}):
        wanted = [repair for repair in repairs if repair.file == path]
        if path.lower().startswith(WORKFLOW_DIR):
            refused |= {repair.entry_id: PATH_FORBIDDEN for repair in wanted}
            continue
        base = snapshot.instruction_files_base.get(path)
        head = snapshot.instruction_files_head.get(path)
        lines = [] if head is None else head.split("\n")
        placed = [] if base is None else _locate(base, lines, wanted, targets)
        applied = {repair.entry_id for _, _, repair in placed}
        refused |= {r.entry_id: CONFLICT_AT_HEAD for r in wanted if r.entry_id not in applied}
        if not placed:
            continue
        if len(files) == MAX_REPAIR_FILES:
            refused |= dict.fromkeys(applied, FILE_LIMIT)
            continue
        files[path] = _rewrite(lines, placed)
        scope[path] = [[start + 1, end] for start, end, _ in placed]
    return AppliedRepairs(files, scope, refused)


def _without_refused(
    verdicts: Sequence[FinalVerdict], refused: dict[str, str]
) -> tuple[FinalVerdict, ...]:
    """A repair that is not applied is never shown as one: the entry goes to a person."""
    update = {"repair": None, "needs_human_review": True}
    return tuple(v.model_copy(update=update) if v.entry_id in refused else v for v in verdicts)


def _refusals(
    validations: Sequence[RepairValidation], refused: dict[str, str]
) -> tuple[RepairValidation, ...]:
    return tuple(
        RepairValidation(entry_id=c.entry_id, ok=False, failed_rules=(refused[c.entry_id],))
        if c.entry_id in refused
        else c
        for c in validations
    )


@dataclass(frozen=True)
class _Planned:
    decision: Decision
    applied: AppliedRepairs
    verdicts: tuple[FinalVerdict, ...]
    validations: tuple[RepairValidation, ...]
    guard: tuple[GuardFinding, ...]
    exempted: tuple[GuardFinding, ...]


def _compute(ctx: RunContext) -> _Planned:
    extract = ctx.output("EXTRACTING", ExtractOutput)
    decision = decide(
        extract,
        ctx.output("EVIDENCE", EvidenceBundle),
        ctx.output("CLASSIFYING", ClassifyStageOutput),
        ctx.output("VERIFYING", VerifyStageOutput),
    )
    repairs = [verdict.repair for verdict in decision.verdicts if verdict.repair]
    snapshot = ctx.output("SNAPSHOTTING", Snapshot)
    applied = apply_repairs(snapshot, extract.head_entries, repairs)
    guard, exempted = exempt_in_place(extract, decision.verified)
    return _Planned(
        decision=decision,
        applied=applied,
        verdicts=_without_refused(decision.verdicts, applied.refused),
        validations=_refusals(decision.validations, applied.refused),
        guard=guard,
        exempted=exempted,
    )


async def _audit(ctx: RunContext, kind: str, payload: dict) -> None:
    await ctx.audit.append("policy", kind, payload, ctx.run_id)


async def _audit_verdicts(ctx: RunContext, planned: _Planned) -> None:
    for entry_id, dropped in planned.decision.dropped_tokens.items():
        payload = {"entry_id": entry_id, "dropped": dropped}
        await _audit(ctx, "repair.stale_token_dropped", payload)
    for verdict in planned.verdicts:
        await _audit(ctx, "verdict.final", verdict.model_dump(mode="json", exclude={"repair"}))
    built = {v.entry_id: v.repair for v in planned.decision.verdicts if v.repair}
    for check in planned.validations:
        repair = built.get(check.entry_id)
        swaps = [s.model_dump() for s in repair.substitutions] if repair else []
        payload = check.model_dump(mode="json") | {"substitutions": swaps}
        await _audit(ctx, "repair.validated", payload)


def _exemption(finding: GuardFinding, planned: _Planned) -> dict:
    causes = set(finding.cause_entry_ids)
    return {
        "rule_id": finding.rule_id,
        "entry_id": finding.entry_id,
        "causes": list(finding.cause_entry_ids),
        "verified": [
            {"base": pair.base_entry_id, "head": pair.head_entry_id}
            for pair in planned.decision.verified
            if causes & {pair.base_entry_id, pair.head_entry_id}
        ],
    }


async def _audit_decisions(
    ctx: RunContext, planned: _Planned, proposals: Sequence[ActionProposal]
) -> None:
    """The decision record (LLD section 11): what was considered, built, refused and why."""
    record = {
        "considered": [v.entry_id for v in planned.verdicts],
        "dropped_cap": ctx.output("EVIDENCE", EvidenceBundle).capped_count,
        "repairs_built": [v.entry_id for v in planned.verdicts if v.repair],
        "repairs_rejected": [
            c.model_dump(mode="json", exclude={"ok"}) for c in planned.validations if not c.ok
        ],
        "proposals": [proposal.action_type.value for proposal in proposals],
        "guard_exempted": [_exemption(finding, planned) for finding in planned.exempted],
    }
    await _audit(ctx, "plan.decisions", record)


def _proposal(ctx: RunContext, action: ActionType, target: str, params: dict) -> ActionProposal:
    key = trigger_job_key(ctx.trigger)
    return ActionProposal(
        action_type=action, idempotency_key=idempotency_key(key, action, target), params=params
    )


def _commit_message(repaired: Sequence[FinalVerdict]) -> str:
    """Counts and ids only (LLD section 8): no repository or model text."""
    noun = "entry" if len(repaired) == 1 else "entries"
    title = f"docs(agents): repair {len(repaired)} stale instruction {noun} [contextproof]"
    lines = (
        f"- {v.entry_id}: {', '.join(s.evidence_id for s in v.repair.substitutions)}"
        for v in repaired
    )
    return "\n".join([title, "", *lines, ""])


async def _view(ctx: RunContext, planned: _Planned) -> ReportInput:
    extract = ctx.output("EXTRACTING", ExtractOutput)
    return ReportInput(
        run_id=ctx.run_id, attempt_no=ctx.attempt_no, trigger=ctx.trigger,
        entries=extract.base_entries, verdicts=planned.verdicts,
        validations=planned.validations,
        evidence=ctx.output("EVIDENCE", EvidenceBundle).evidence, outcomes=(),
        guard=planned.guard, policy=extract.policy, notes=(),
        anchor=await ctx.audit.anchor(ctx.run_id), models=(), cost_usd=ctx.cost_usd,
        secrets=ctx.settings.secret_values(),
    )  # fmt: skip


async def _repair_proposals(ctx: RunContext, planned: _Planned) -> tuple[ActionProposal, ...]:
    """Nothing to write, or a fork: no proposal (T17)."""
    if not planned.applied.files or ctx.trigger.is_fork:
        return ()
    trigger = ctx.trigger
    branch = planned_branch(trigger)
    title, body = compose_repair_pr(await _view(ctx, planned))
    commit = {
        "branch": branch,
        "base_sha": trigger.head_sha,
        "files": json.dumps(planned.applied.files, sort_keys=True),
        "message": _commit_message([v for v in planned.verdicts if v.repair]),
        "scope": json.dumps(planned.applied.scope, sort_keys=True),
    }
    pull = {"head": branch, "base": trigger.head_ref, "title": title, "body": body}
    return (
        _proposal(ctx, ActionType.CREATE_REPAIR_BRANCH, branch, commit),
        _proposal(ctx, ActionType.OPEN_PULL_REQUEST, f"{branch}->{trigger.head_ref}", pull),
    )


async def run(ctx: RunContext) -> PlanOutput:
    # Off the event loop, so the kill-switch watcher keeps polling on large inputs.
    planned = await asyncio.to_thread(_compute, ctx)
    await _audit_verdicts(ctx, planned)
    proposals = await _repair_proposals(ctx, planned)
    await _audit_decisions(ctx, planned, proposals)
    return PlanOutput(
        final_verdicts=planned.verdicts,
        validations=planned.validations,
        proposals=proposals,
        new_file_contents=planned.applied.files if proposals else {},
        verified_repairs=planned.decision.verified,
        effective_guard_findings=planned.guard,
    )
