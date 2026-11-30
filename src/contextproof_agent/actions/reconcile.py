"""Read-only reconciliation, one read per action (AGENT_STATE_MACHINE section 6, ADR-023).

The only module that may call `InFlightRegistry.run_reconcile`: these reads run even while
the kill switch is engaged.
"""

import hashlib
import json
import logging
from collections.abc import Coroutine, Mapping
from typing import Any, NamedTuple

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.domain.models import (
    ActionOutcome,
    ActionProposal,
    ActionStatus,
    ActionType,
    RepoRef,
)
from contextproof_agent.forge.base import ForgePort
from contextproof_agent.store.actions import ActionRow

# LLD section 8: the footer carries volatile values, so it is not part of the content id.
COMMENT_FOOTER_PREFIX = "Posted by ContextProof Agent (automation)"
NO_EFFECT = "RECONCILED_NO_EFFECT"
BRANCH_CONFLICT = "BRANCH_CONFLICT"
CANCEL_STATES = frozenset({"cancel_requested", "cancel_outcome_unknown"})
EFFECT_STATUSES = frozenset({"executed", "executed_before_cancel"})
UNRESOLVED_STATUSES = CANCEL_STATES | {"attempted"}
# Never counted against an action cap (API_CONTRACTS section 3.1 step 4).
UNCOUNTED_STATUSES = frozenset({"blocked_policy", "blocked_kill_switch", "skipped_duplicate"})

logger = logging.getLogger(__name__)


class Found(NamedTuple):
    forge_ref: str | None
    description: str


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _comment_digest(body: str) -> str:
    lines = body.rstrip().splitlines()
    if lines and lines[-1].startswith(COMMENT_FOOTER_PREFIX):
        lines.pop()
    return _digest("\n".join(lines))


def expected_content(action_type: ActionType, params: Mapping[str, str | int]) -> dict[str, str]:
    """Digests stored beside the params, because large values are stored as hashes only."""
    if action_type == ActionType.CREATE_REPAIR_BRANCH:
        files = json.loads(str(params["files"]))
        return {"file_digests": json.dumps({path: _digest(text) for path, text in files.items()})}
    if action_type == ActionType.UPSERT_COMMENT:
        return {"body_digest": _comment_digest(str(params["body"]))}
    return {}


def is_unresolved(row: ActionRow) -> bool:
    """API 3.1 step 7: reconcile before anything is executed again."""
    return row.status not in EFFECT_STATUSES and (row.sent or row.status in UNRESOLVED_STATUSES)


def is_already_closed(row: ActionRow, outcome: ActionOutcome) -> bool:
    """The dispatch was closed as having no effect, and its event is already recorded."""
    return (row.status, row.detail) == ("failed", NO_EFFECT) and outcome.detail == NO_EFFECT


def stored_outcome(row: ActionRow) -> ActionOutcome:
    return ActionOutcome(**row.model_dump(include=set(ActionOutcome.model_fields)))


async def _is_planned_commit(forge: ForgePort, repo: RepoRef, row: ActionRow, sha: str) -> bool:
    """ASM section 6: one parent, exactly the planned files modified, identical content."""
    base_sha = str(row.params["base_sha"])
    planned = json.loads(str(row.params["file_digests"]))
    parents, _tree = await forge.get_commit(repo, sha)
    if parents != (base_sha,):
        return False
    changes, truncated = await forge.compare_paths(repo, base_sha, sha)
    if truncated or {change.path for change in changes} != set(planned):
        return False
    if any(change.status != "modified" for change in changes):
        return False
    for path, digest in planned.items():
        content = await forge.read_file(repo, path, sha)
        if content is None or _digest(content) != digest:
            return False
    return True


async def _find_branch(forge: ForgePort, repo: RepoRef, row: ActionRow) -> Found | None:
    branch = str(row.params["branch"])
    sha = await forge.get_ref_sha(repo, branch)
    if sha is None:
        return None
    return Found(sha, f"branch {branch} at {sha}")


async def _find_pull_request(forge: ForgePort, repo: RepoRef, row: ActionRow) -> Found | None:
    head, base = str(row.params["head"]), str(row.params["base"])
    url = await forge.find_open_pr_by_head(repo, head, base)
    return Found(url, f"pull request {url}") if url else None


async def _find_comment(forge: ForgePort, repo: RepoRef, row: ActionRow) -> Found | None:
    pr_number, marker = int(str(row.params["pr_number"])), str(row.params["marker"])
    comment = await forge.find_comment_by_marker(repo, pr_number, marker)
    if comment is None or _comment_digest(comment[1]) != row.params["body_digest"]:
        return None
    return Found(comment[0], f"comment {comment[0]}")


async def _find_status(forge: ForgePort, repo: RepoRef, row: ActionRow) -> Found | None:
    sha, context = str(row.params["sha"]), str(row.params["context"])
    current = await forge.get_status(repo, sha, context)
    if current != (row.params["state"], row.params["description"]):
        return None
    return Found(None, f"status {context} on {sha[:7]}")


FINDERS = {
    ActionType.CREATE_REPAIR_BRANCH: _find_branch,
    ActionType.OPEN_PULL_REQUEST: _find_pull_request,
    ActionType.UPSERT_COMMENT: _find_comment,
    ActionType.SET_STATUS: _find_status,
}


def outcome_for(
    subject: ActionRow | ActionProposal,
    status: ActionStatus,
    detail: str,
    forge_ref: str | None = None,
) -> ActionOutcome:
    # Unvalidated so that a refused, unknown action type can still be recorded.
    return ActionOutcome.model_construct(
        idempotency_key=subject.idempotency_key, action_type=subject.action_type,
        status=status, detail=detail, forge_ref=forge_ref,
    )  # fmt: skip


async def _is_verified(
    inflight: InFlightRegistry, check: Coroutine[Any, Any, bool], key: str
) -> bool:
    """Once the ref exists, a read that fails counts against the commit."""
    try:
        return await inflight.run_reconcile(check)
    except Exception:
        logger.exception("could not verify the repair branch of %s", key)
        return False


async def reconcile_row(
    inflight: InFlightRegistry,
    forge: ForgePort,
    repo: RepoRef,
    row: ActionRow,
    *,
    if_absent: ActionStatus,
) -> ActionOutcome:
    """What the forge says happened to this row's write. Records nothing."""
    if not row.sent and not row.params:  # a refusal that was never finished: nothing to find
        return outcome_for(row, if_absent, NO_EFFECT)
    try:
        found = await inflight.run_reconcile(FINDERS[row.action_type](forge, repo, row))
    except Exception as err:  # any failed read leaves the effect unknown
        logger.exception("reconciliation read for %s failed", row.idempotency_key)
        detail = f"RECONCILE_READ_FAILED: {type(err).__name__}"
        return outcome_for(row, "cancel_outcome_unknown", detail)
    if found is None:
        return outcome_for(row, if_absent, NO_EFFECT)
    if row.action_type == ActionType.CREATE_REPAIR_BRANCH:
        check = _is_planned_commit(forge, repo, row, str(found.forge_ref))
        if not await _is_verified(inflight, check, row.idempotency_key):
            return outcome_for(row, "failed", BRANCH_CONFLICT)
    status: ActionStatus = "executed"
    if row.status in CANCEL_STATES:
        status = "executed_before_cancel"
    return outcome_for(row, status, f"found {found.description}", found.forge_ref)
