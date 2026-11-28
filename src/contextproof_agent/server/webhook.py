"""POST /webhooks/github (COMPONENT_DESIGN C3, API_CONTRACTS section 4). Owner WP-15.

Order: size cap, HMAC over the raw body, strict parsing, event filter, self-trigger ignore,
allowlist, resolution through the job key, record. Nothing is written before the signature holds.
"""

import hashlib
import hmac
import json
import logging
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from uuid import uuid4

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from contextproof_agent.domain.models import RepoRef, Trigger
from contextproof_agent.runtime.wiring import Runtime
from contextproof_agent.store.jobs import RERUNNABLE, Job

MAX_BODY_BYTES = 5 * 1024 * 1024
MAX_STORED_PAYLOAD_BYTES = 1024 * 1024
MAX_PR_NUMBER = 99_999_999  # eight digits, as in the repair branch pattern
REJECTION_LOG_INTERVAL_SECONDS = 10.0
ACCEPTED_ACTIONS = frozenset({"opened", "synchronize", "reopened", "ready_for_review"})
AGENT_BRANCH_PATTERN = re.compile(r"contextproof/repair/pr-[0-9]{1,8}-[0-9a-f]{7}")
DELIVERY_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,100}")
REPO_NAME_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
# RecursionError: deeply nested JSON must be a 400, not a 500.
MALFORMED_ERRORS = (ValueError, KeyError, TypeError, AttributeError, RecursionError)
SELECT_DELIVERY_JOB = "SELECT job_id FROM deliveries WHERE delivery_id = ? AND job_id IS NOT NULL"
# One row per delivery id. A repeat is counted and follows the attempt it resolved to; what the row
# says about the request is set by the first receipt, or by the first one that produced a job.
GAINS_FIRST_JOB = "deliveries.job_id IS NULL AND excluded.job_id IS NOT NULL"
UPSERT_DELIVERY = (
    "INSERT INTO deliveries"
    " (delivery_id, event, repo, received_at, payload_json, outcome, job_id)"
    " VALUES (?, ?, ?, ?, ?, ?, ?)"
    " ON CONFLICT(delivery_id) DO UPDATE SET"
    " received_count = deliveries.received_count + 1,"
    " last_received_at = excluded.received_at,"
    " job_id = COALESCE(excluded.job_id, deliveries.job_id), "
) + ", ".join(
    f"{column} = CASE WHEN {GAINS_FIRST_JOB} THEN excluded.{column} ELSE deliveries.{column} END"
    for column in ("event", "repo", "payload_json", "outcome")
)

logger = logging.getLogger(__name__)
router = APIRouter()


@dataclass(frozen=True)
class Delivery:
    """What the `deliveries` table keeps about one signed request."""

    delivery_id: str
    event: str
    repo: str
    payload_json: str


@dataclass(frozen=True)
class Resolution:
    """What a delivery led to. `exhausted` is the job whose attempt limit absorbed it."""

    outcome: str
    job_id: str | None = None
    exhausted: Job | None = None


class RejectionLog:
    """Rejected requests are counted in memory and reported at most once per interval."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._unreported = 0
        self._next_report_at = float("-inf")

    def record(self, status: int, code: str) -> None:
        """Takes no request content: unauthenticated input never reaches the log."""
        self._unreported += 1
        now = self._clock()
        if now < self._next_report_at:
            return
        logger.warning(
            "webhook: %d rejected request(s) since the last report; latest %d %s",
            self._unreported,
            status,
            code,
        )
        self._unreported = 0
        self._next_report_at = now + REJECTION_LOG_INTERVAL_SECONDS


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
    fields = {
        "repo": RepoRef(owner=owner, name=name),
        "delivery_id": f"local-{uuid4()}",
        "pr_number": payload["number"],
        "base_sha": pull["base"]["sha"],
        "head_sha": pull["head"]["sha"],
        "base_ref": pull["base"]["ref"],
        "head_ref": pull["head"]["ref"],
        "head_repo_full_name": pull["head"]["repo"]["full_name"],
        "default_branch": repository["default_branch"],
    }
    trigger = Trigger.model_validate(fields, strict=True)
    if not 0 < trigger.pr_number <= MAX_PR_NUMBER:
        raise ValueError("pull request number out of range")
    trigger.model_dump_json()  # raises on lone surrogates, which the database cannot store
    return trigger


def _parse_payload(body: bytes) -> dict:
    payload = json.loads(body.decode("utf-8"))
    if not isinstance(payload, dict):
        raise TypeError("payload is not a JSON object")
    return payload


def _repo_name(payload: dict) -> str:
    """Repository of any event, or "" when the payload does not name a well-formed one."""
    repository = payload.get("repository")
    name = repository.get("full_name") if isinstance(repository, dict) else None
    return name if isinstance(name, str) and REPO_NAME_PATTERN.fullmatch(name) else ""


def _parse_delivery(request: Request, body: bytes) -> tuple[Delivery, Trigger | None]:
    """Raises one of MALFORMED_ERRORS for anything that is not a well-formed delivery."""
    delivery_id = request.headers.get("X-GitHub-Delivery")
    if delivery_id is None:
        delivery_id = f"local-{uuid4()}"
    elif not DELIVERY_ID_PATTERN.fullmatch(delivery_id):
        raise ValueError("malformed delivery id")
    event = request.headers.get("X-GitHub-Event", "")
    payload = _parse_payload(body)
    trigger = trigger_from_event(event, payload)
    delivery = Delivery(
        delivery_id=delivery_id,
        event="pull_request" if event == "pull_request" else "other",
        repo=_repo_name(payload),
        payload_json=body[:MAX_STORED_PAYLOAD_BYTES].decode("utf-8", errors="ignore"),
    )
    if trigger is not None:
        trigger = trigger.model_copy(update={"delivery_id": delivery_id})
    return delivery, trigger


def _attempt_limit_event(job: Job) -> dict:
    """`run.*` payload (AGENT_STATE_MACHINE section 8)."""
    return {
        "run_id": job.job_id,
        "stage": job.state,
        "attempt": job.attempt,
        "attempt_no": job.attempt_no,
    }


async def _record(runtime: Runtime, delivery: Delivery, resolution: Resolution) -> None:
    """The delivery row and its audit events commit together."""
    outcome, job = resolution.outcome, resolution.exhausted
    event = {
        "delivery_id": delivery.delivery_id,
        "event": delivery.event,
        "repo": delivery.repo,
        "outcome": outcome,
    }

    def op(conn: sqlite3.Connection) -> None:
        row = (delivery.delivery_id, delivery.event, delivery.repo, runtime.db.now(),
               delivery.payload_json, outcome, resolution.job_id)  # fmt: skip
        conn.execute(UPSERT_DELIVERY, row)
        runtime.audit.append_in(conn, "system", "delivery.received", event)
        if job:
            payload = _attempt_limit_event(job)
            runtime.audit.append_in(conn, "system", "run.attempt_limit", payload, job.job_id)

    await runtime.db.write(op)


async def _bound_trigger(runtime: Runtime, delivery: Delivery, trigger: Trigger) -> Trigger:
    """A known delivery id keeps the job key it first produced, whatever payload it now carries."""
    row = await runtime.db.read(
        lambda conn: conn.execute(SELECT_DELIVERY_JOB, (delivery.delivery_id,)).fetchone()
    )
    if row is None:
        return trigger
    known = await runtime.jobs.get(row["job_id"])
    return known.trigger.model_copy(update={"delivery_id": delivery.delivery_id})


async def _resolve(runtime: Runtime, trigger: Trigger) -> Resolution:
    """Job-key rules of AGENT_STATE_MACHINE section 1.3."""
    job_id, created = await runtime.jobs.create_or_get(trigger)
    if created:
        return Resolution("enqueued", job_id)
    job = await runtime.jobs.get(job_id)
    is_exhausted = job.state in RERUNNABLE and job.attempt_no >= runtime.jobs.max_attempts
    return Resolution("duplicate", job_id, job if is_exhausted else None)


def _is_allowed(runtime: Runtime, trigger: Trigger) -> bool:
    return trigger.repo.full_name in runtime.settings.repo_allowlist


async def _refuse(runtime: Runtime, delivery: Delivery) -> Response:
    """Not allowlisted: the delivery is recorded without its payload."""
    await _record(runtime, replace(delivery, payload_json="{}"), Resolution("rejected"))
    return _error(403, "REPO_NOT_ALLOWED", "repository is not allowlisted")


async def _enqueue(runtime: Runtime, delivery: Delivery, trigger: Trigger) -> Response:
    """The job is stored before the delivery row, so a crash between the two is repaired by a
    redelivery (the job key absorbs it)."""
    trigger = await _bound_trigger(runtime, delivery, trigger)
    if not _is_allowed(runtime, trigger):  # the job that would run, not only the payload sent
        return await _refuse(runtime, delivery)
    resolution = await _resolve(runtime, trigger)
    await _record(runtime, delivery, resolution)
    data = {"job_id": resolution.job_id, "duplicate": resolution.outcome == "duplicate"}
    return JSONResponse({"data": data, "error": None}, status_code=202)


def _error(status: int, code: str, message: str) -> JSONResponse:
    content = {"data": None, "error": {"code": code, "message": message}}
    return JSONResponse(content, status_code=status)


def _reject(request: Request, status: int, code: str, message: str) -> JSONResponse:
    """400, 401 and 413: counted in memory, never written to the database."""
    request.app.state.rejections.record(status, code)
    return _error(status, code, message)


async def _read_capped(request: Request) -> bytes | None:
    """The raw body, or None as soon as it exceeds the cap; the rest is never buffered."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            return None
    return bytes(body)


@router.post("/webhooks/github")
async def receive(request: Request) -> Response:
    runtime = request.app.state.runtime
    try:
        body = await _read_capped(request)
    except ClientDisconnect:
        return _reject(request, 400, "MALFORMED_PAYLOAD", "body was not received completely")
    if body is None:
        return _reject(request, 413, "PAYLOAD_TOO_LARGE", "body exceeds 5 MB")
    secret = runtime.settings.webhook_secret.get_secret_value()
    if not verify_signature(secret, body, request.headers.get("X-Hub-Signature-256")):
        return _reject(request, 401, "INVALID_SIGNATURE", "signature verification failed")
    try:
        delivery, trigger = _parse_delivery(request, body)
    except MALFORMED_ERRORS:
        return _reject(request, 400, "MALFORMED_PAYLOAD", "payload is not a valid webhook event")
    if trigger is None:
        await _record(runtime, delivery, Resolution("ignored"))
        return Response(status_code=204)
    if not _is_allowed(runtime, trigger):
        return await _refuse(runtime, delivery)
    # ponytail: one lock for all deliveries, so a reused delivery id cannot slip between the
    # lookup and the record. Key it by delivery id if ingress throughput ever matters.
    async with request.app.state.enqueue_lock:
        return await _enqueue(runtime, delivery, trigger)
