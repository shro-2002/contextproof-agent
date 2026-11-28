"""Report composer (LLD section 11). WP-01 stub with fixed template text; owner WP-07.

Only trusted values (PR number, run id, counts) appear in outbound text.
"""

from contextproof_agent.domain.models import (
    ActionOutcome,
    ActionProposal,
    ActionType,
    Entry,
    Evidence,
    FinalVerdict,
    FrozenModel,
    GuardFinding,
    ModelUsage,
    PolicyLoadResult,
    Trigger,
)
from contextproof_agent.store.jobs import idempotency_key, trigger_job_key

SUMMARY_MARKER = "<!-- contextproof:summary -->"
STATUS_CONTEXTS = ("contextproof/memory", "contextproof/policy-guard")
STATUS_KEY_CHARS = 12


class ReportInput(FrozenModel):
    run_id: str
    attempt_no: int
    trigger: Trigger
    entries: tuple[Entry, ...]
    verdicts: tuple[FinalVerdict, ...]
    evidence: tuple[Evidence, ...]
    outcomes: tuple[ActionOutcome, ...]
    guard: tuple[GuardFinding, ...]
    policy: PolicyLoadResult
    notes: tuple[str, ...]
    anchor: str
    models: tuple[ModelUsage, ...]
    cost_usd: float


def compose_comment(ctx_view: ReportInput) -> str:
    head = ctx_view.trigger.head_sha[:7]
    return (
        f"{SUMMARY_MARKER}\n### ContextProof: agent instruction check for {head}\n"
        f"[skeleton] {len(ctx_view.verdicts)} entry verdicts\n"
        f"Posted by ContextProof Agent (automation) · run `{ctx_view.run_id}` "
        f"attempt {ctx_view.attempt_no} · audit: `{ctx_view.anchor}`\n"
    )


def compose_repair_pr(ctx_view: ReportInput) -> tuple[str, str]:
    title = f"ContextProof: [skeleton] repair for #{ctx_view.trigger.pr_number}"
    body = (
        "Opened automatically by ContextProof Agent (automation). "
        "Review and merge manually; the agent never merges.\n"
        f"run `{ctx_view.run_id}` · audit: `{ctx_view.anchor}`\n"
    )
    return title, body


def compose_statuses(ctx_view: ReportInput) -> list[ActionProposal]:
    trigger = ctx_view.trigger
    key = trigger_job_key(trigger)
    proposals = []
    for context in STATUS_CONTEXTS:
        state, description = "success", "[skeleton] stub analysis completed"
        content = idempotency_key(state, description)[:STATUS_KEY_CHARS]
        proposals.append(
            ActionProposal(
                action_type=ActionType.SET_STATUS,
                idempotency_key=idempotency_key(
                    key,
                    f"a{ctx_view.attempt_no}",
                    ActionType.SET_STATUS,
                    f"{trigger.head_sha}:{context}",
                    content,
                ),
                params={
                    "sha": trigger.head_sha,
                    "context": context,
                    "state": state,
                    "description": description,
                },
            )
        )
    return proposals
