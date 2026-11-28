"""Read-only reconciliation, one read per action (AGENT_STATE_MACHINE section 6, ADR-023).

The only module that may call `InFlightRegistry.run_reconcile`: these reads run even while
the kill switch is engaged.
"""

import hashlib
import json
import logging
from collections.abc import Mapping
from typing import NamedTuple

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.domain.errors import BranchTampered
from contextproof_agent.domain.models import ActionOutcome, ActionStatus, ActionType, RepoRef
from contextproof_agent.forge.base import ForgePort
from contextproof_agent.store.actions import ActionRow

# LLD section 8: the footer carries volatile values, so it is not part of the content id.
COMMENT_FOOTER_PREFIX = "Posted by ContextProof Agent (automation)"
NO_EFFECT = "RECONCILED_NO_EFFECT"
BRANCH_CONFLICT = "BRANCH_CONFLICT"
CANCEL_STATES = frozenset({"cancel_requested", "cancel_outcome_unknown"})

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


async def _is_planned_commit(forge: ForgePort, repo: RepoRef, row: ActionRow, sha: str) -> bool:
    base_sha = str(row.params["base_sha"])
    parents, _tree = await forge.get_commit(repo, sha)
    if parents != (base_sha,):
        return False
    # ponytail: ForgePort cannot compute the planned tree sha, so this compares the path list
    # and the planned files. A commit that also edits another existing file passes; closing
    # that needs a tree read or build on ForgePort.
    if set(await forge.list_tree(repo, sha)) != set(await forge.list_tree(repo, base_sha)):
        return False
    for path, digest in json.loads(str(row.params["file_digests"])).items():
        content = await forge.read_file(repo, path, sha)
        if content is None or _digest(content) != digest:
            return False
    return True


async def _find_branch(forge: ForgePort, repo: RepoRef, row: ActionRow) -> Found | None:
    branch = str(row.params["branch"])
    sha = await forge.get_ref_sha(repo, branch)
    if sha is None:
        return None
    if not await _is_planned_commit(forge, repo, row, sha):
        raise BranchTampered(BRANCH_CONFLICT, branch=branch)
    return Found(sha, f"branch {branch} at {sha}")


async def _find_pull_request(forge: ForgePort, repo: RepoRef, row: ActionRow) -> Found | None:
    url = await forge.find_open_pr_by_head(repo, str(row.params["head"]))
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


def _outcome(
    row: ActionRow, status: ActionStatus, detail: str, forge_ref: str | None = None
) -> ActionOutcome:
    return ActionOutcome(
        idempotency_key=row.idempotency_key, action_type=row.action_type,
        status=status, detail=detail, forge_ref=forge_ref,
    )  # fmt: skip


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
        return _outcome(row, if_absent, NO_EFFECT)
    try:
        found = await inflight.run_reconcile(FINDERS[row.action_type](forge, repo, row))
    except BranchTampered:
        return _outcome(row, "failed", BRANCH_CONFLICT)
    except Exception as err:  # any failed read leaves the effect unknown
        logger.exception("reconciliation read for %s failed", row.idempotency_key)
        detail = f"RECONCILE_READ_FAILED: {type(err).__name__}"
        return _outcome(row, "cancel_outcome_unknown", detail)
    if found is None:
        return _outcome(row, if_absent, NO_EFFECT)
    status: ActionStatus = "executed"
    if row.status in CANCEL_STATES:
        status = "executed_before_cancel"
    return _outcome(row, status, f"found {found.description}", found.forge_ref)
