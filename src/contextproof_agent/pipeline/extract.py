"""EXTRACTING: entries at the merge base and head, policy marking and the structural guard."""

import asyncio
from collections.abc import Mapping

from contextproof_agent.analysis.instructions import extract_entries, mark_edited_in_pr
from contextproof_agent.domain.models import Entry, ExtractOutput, Snapshot
from contextproof_agent.policy.guard import guard_findings
from contextproof_agent.policy.registry import dangling_rules, load_policy, mark_entries
from contextproof_agent.runtime.stages import RunContext

name = "EXTRACTING"
POLICY_PATH = ".contextproof/policy.yml"


def _extract_all(files: Mapping[str, str]) -> list[Entry]:
    return [entry for path in sorted(files) for entry in extract_entries(path, files[path]).entries]


def _changed_paths(snapshot: Snapshot) -> set[str]:
    """Both sides of a rename count: the old path was modified too."""
    return {
        path
        for change in snapshot.changed_files
        for path in (change.path, change.previous_path)
        if path
    }


def _extract_output(snapshot: Snapshot) -> ExtractOutput:
    policy = load_policy(snapshot.policy_file)
    policy = policy.model_copy(update={"source_ref": snapshot.default_branch_sha})
    changed = _changed_paths(snapshot)
    # `instruction_files_base` holds merge-base content, never the base branch tip (ARCH-05).
    unmarked_base = _extract_all(snapshot.instruction_files_base)
    unmarked_head = _extract_all(snapshot.instruction_files_head)
    edited_base = mark_edited_in_pr(unmarked_base, unmarked_head, changed)
    base = mark_entries(edited_base, policy.rules)
    head = mark_entries(unmarked_head, policy.rules)
    findings = guard_findings(
        base,
        head,
        policy.rules,
        base_texts=snapshot.instruction_files_base,
        head_texts=snapshot.instruction_files_head,
    )
    dangling = dangling_rules(policy.rules, _extract_all(snapshot.policy_target_files))
    return ExtractOutput(
        base_entries=tuple(base),
        head_entries=tuple(head),
        policy=policy,
        guard_findings=tuple(findings),
        dangling_rule_ids=tuple(dangling),
        policy_file_changed_in_pr=POLICY_PATH in changed,
    )


async def run(ctx: RunContext) -> ExtractOutput:
    snapshot = ctx.output("SNAPSHOTTING", Snapshot)
    # Off the event loop: files at the caps take seconds of CPU.
    output = await asyncio.to_thread(_extract_output, snapshot)
    summary = {
        "count_base": len(output.base_entries),
        "count_head": len(output.head_entries),
        "files": sorted(snapshot.instruction_files_base | snapshot.instruction_files_head),
    }
    await ctx.audit.append("system", "entries.extracted", summary, ctx.run_id)
    return output
