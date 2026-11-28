"""EXTRACTING. WP-01 stub: one paragraph entry per instruction file; owner WP-03."""

import hashlib

from contextproof_agent.domain.models import Entry, ExtractOutput, Snapshot
from contextproof_agent.policy.guard import guard_findings
from contextproof_agent.policy.registry import dangling_rules, load_policy, mark_entries
from contextproof_agent.runtime.stages import RunContext

name = "EXTRACTING"
ENTRY_ID_CHARS = 12


def _whole_file_entry(path: str, text: str) -> Entry:
    normalized = " ".join(text.split())
    digest = hashlib.sha256(f"{path}\n{normalized}".encode()).hexdigest()
    return Entry(
        entry_id=f"ent_{digest[:ENTRY_ID_CHARS]}", file=path, heading_path=(), kind="paragraph",
        text=text.strip(), line_start=1, line_end=max(1, len(text.splitlines())),
        normative=False, protected=False, policy_rule_id=None, edited_in_pr=False,
    )  # fmt: skip


async def run(ctx: RunContext) -> ExtractOutput:
    snapshot = ctx.output("SNAPSHOTTING", Snapshot)
    policy = load_policy(snapshot.policy_file)
    policy = policy.model_copy(update={"source_ref": snapshot.default_branch_sha})
    base, head = (
        mark_entries(
            [_whole_file_entry(path, text) for path, text in sorted(files.items())], policy.rules
        )
        for files in (snapshot.instruction_files_base, snapshot.instruction_files_head)
    )
    findings = guard_findings(
        base,
        head,
        policy.rules,
        base_texts=snapshot.instruction_files_base,
        head_texts=snapshot.instruction_files_head,
    )
    return ExtractOutput(
        base_entries=tuple(base),
        head_entries=tuple(head),
        policy=policy,
        guard_findings=tuple(findings),
        dangling_rule_ids=tuple(dangling_rules(policy.rules, ())),
        policy_file_changed_in_pr=False,
    )
