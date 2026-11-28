"""POST /webhooks/github. WP-01 stub; owner WP-15.

The HMAC is verified over the raw body before anything is parsed or stored.
"""

import hashlib
import hmac
import json
import re
from uuid import uuid4

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from contextproof_agent.domain.models import Trigger

MAX_BODY_BYTES = 5 * 1024 * 1024
ACCEPTED_ACTIONS = frozenset({"opened", "synchronize", "reopened", "ready_for_review"})
AGENT_BRANCH_PATTERN = re.compile(r"contextproof/repair/pr-[0-9]{1,8}-[0-9a-f]{7}")

router = APIRouter()


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    if not header:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header.encode())


def _is_own_repair_pr(head: dict, repo_full_name: str) -> bool:
    """Only our repair branches in the same repository; a branch name alone is author-controlled."""
    same_repo = head["repo"]["full_name"] == repo_full_name
    return same_repo and AGENT_BRANCH_PATTERN.fullmatch(head["ref"]) is not None


def trigger_from_event(event: str, payload: dict) -> Trigger | None:
    """None for ignored events. The route supplies the real delivery id."""
    if event != "pull_request" or payload["action"] not in ACCEPTED_ACTIONS:
        return None
    pull, repository = payload["pull_request"], payload["repository"]
    if _is_own_repair_pr(pull["head"], repository["full_name"]):
        return None
    owner, _, name = repository["full_name"].partition("/")
    return Trigger.model_validate(
        {
            "repo": {"owner": owner, "name": name},
            "delivery_id": f"local-{uuid4()}",
            "pr_number": payload["number"],
            "base_sha": pull["base"]["sha"],
            "head_sha": pull["head"]["sha"],
            "base_ref": pull["base"]["ref"],
            "head_ref": pull["head"]["ref"],
            "head_repo_full_name": pull["head"]["repo"]["full_name"],
            "default_branch": repository["default_branch"],
        }
    )


def _error(status: int, code: str, message: str) -> JSONResponse:
    content = {"data": None, "error": {"code": code, "message": message}}
    return JSONResponse(content, status_code=status)


@router.post("/webhooks/github")
async def receive(request: Request) -> Response:
    runtime = request.app.state.runtime
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        return _error(413, "PAYLOAD_TOO_LARGE", "body exceeds 5 MB")
    secret = runtime.settings.webhook_secret.get_secret_value()
    if not verify_signature(secret, body, request.headers.get("X-Hub-Signature-256")):
        return _error(401, "INVALID_SIGNATURE", "signature verification failed")
    try:
        trigger = trigger_from_event(request.headers.get("X-GitHub-Event", ""), json.loads(body))
    except (ValueError, KeyError, TypeError, AttributeError):
        return _error(400, "MALFORMED_PAYLOAD", "payload is not a valid pull_request event")
    if trigger is None:
        return Response(status_code=204)
    if trigger.repo.full_name not in runtime.settings.repo_allowlist:
        return _error(403, "REPO_NOT_ALLOWED", "repository is not allowlisted")
    delivery = request.headers.get("X-GitHub-Delivery") or trigger.delivery_id
    job_id, created = await runtime.jobs.create_or_get(
        trigger.model_copy(update={"delivery_id": delivery})
    )
    data = {"job_id": job_id, "duplicate": not created}
    return JSONResponse({"data": data, "error": None}, status_code=202)
