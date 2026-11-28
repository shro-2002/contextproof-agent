"""EXTRACTING: entries at the merge base and head, policy marking and the structural guard."""

import asyncio
from collections.abc import Collection, Mapping

from contextproof_agent.analysis.instructions import (
    MAX_INSTRUCTION_FILES,
    discover_instruction_files,
    extract_entries,
    is_rejected_instruction_path,
    mark_edited_in_pr,
)
from contextproof_agent.domain.models import Entry, ExtractOutput, Snapshot
from contextproof_agent.policy.guard import guard_findings
from contextproof_agent.policy.registry import (
    dangling_rules,
    incomplete_rules,
    load_policy,
    mark_entries,
)
from contextproof_agent.runtime.stages import RunContext

name = "EXTRACTING"
POLICY_PATH = ".contextproof/policy.yml"


def _is_discovered(path: str) -> bool:
    return bool(discover_instruction_files([path]))


def _read_version(
    files: Mapping[str, str], refused: Collection[str]
) -> tuple[list[Entry], set[str]]:
    """Entries of one version, and the paths not read in full there (LLD section 2.2)."""
    rejected = set(filter(is_rejected_instruction_path, files))
    readable = files.keys() - rejected
    unread = (set(refused) - files.keys()) | rejected
    # A refused instruction path still takes its place in the sorted file limit.
    paths = sorted(readable | set(filter(_is_discovered, unread)))
    incomplete = unread | set(paths[MAX_INSTRUCTION_FILES:])
    entries: list[Entry] = []
    for path in [p for p in paths[:MAX_INSTRUCTION_FILES] if p in files]:
        result = extract_entries(path, files[path])
        entries.extend(result.entries)
        if result.truncated or result.too_long:
            incomplete.add(path)
    return entries, incomplete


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
    refused = snapshot.oversized_files
    # `instruction_files_base` holds merge-base content, never the base branch tip (ARCH-05).
    unmarked_base, base_gaps = _read_version(snapshot.instruction_files_base, refused)
    unmarked_head, head_gaps = _read_version(snapshot.instruction_files_head, refused)
    tip_entries, tip_gaps = _read_version(snapshot.policy_target_files, refused)
    # A forge may leave a refused path out of the file maps; a changed one is still listed.
    rejected_changes = set(filter(is_rejected_instruction_path, changed))
    incomplete = frozenset(base_gaps | head_gaps | tip_gaps | rejected_changes)
    edited_base = mark_edited_in_pr(unmarked_base, unmarked_head, changed)
    base = mark_entries(edited_base, policy.rules)
    head = mark_entries(unmarked_head, policy.rules)
    findings = guard_findings(
        base,
        head,
        policy.rules,
        base_texts=snapshot.instruction_files_base,
        head_texts=snapshot.instruction_files_head,
        incomplete_files=incomplete,
    )
    # Only the default tip decides whether a rule dangles.
    dangling = dangling_rules(policy.rules, tip_entries, incomplete_files=frozenset(tip_gaps))
    return ExtractOutput(
        base_entries=tuple(base),
        head_entries=tuple(head),
        policy=policy,
        guard_findings=tuple(findings),
        dangling_rule_ids=tuple(dangling),
        policy_file_changed_in_pr=POLICY_PATH in changed,
        incomplete_files=tuple(sorted(incomplete)),
        incomplete_rule_ids=tuple(incomplete_rules(policy.rules, incomplete)),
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
