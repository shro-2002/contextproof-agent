"""Dashboard, read API, event stream and control routes (COMPONENT_DESIGN C14, API section 4).

Every route here first checks the Host header (DNS rebinding) and the peer address
(THREAT_MODEL T13).
The control routes then check the admin token, and only then read the body.
"""

import asyncio
import hmac
import sqlite3
from collections import Counter
from collections.abc import AsyncIterator, Callable, Coroutine
from functools import partial
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from contextproof_agent.audit.log import event_record
from contextproof_agent.config import LOOPBACK_HOSTS, MIN_ADMIN_TOKEN_CHARS
from contextproof_agent.control.killswitch import MAX_REASON_CHARS
from contextproof_agent.domain.models import (
    ActionOutcome,
    AuditEvent,
    FinalVerdict,
    FrozenModel,
    PlanOutput,
)

STATIC_DIR = Path(__file__).parent / "static"
STATIC_HEADERS = {
    "Content-Security-Policy": "default-src 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
LOOPBACK_NAMES = ("127.0.0.1", "localhost")
BEARER = "Bearer "
DEFAULT_PAGE = 20
MAX_PAGE = 100
BACKLOG_EVENTS = 200
STREAM_POLL_S = 0.25
NO_MODEL = "no model call"

SELECT_RUNS = (
    "SELECT job_id, job_key, attempt_no, repo, pr_number,"
    " json_extract(trigger_json, '$.head_sha') AS head_sha, state,"
    " created_at, started_at, updated_at, cost_usd FROM jobs"
)
ONE_RUN = f"{SELECT_RUNS} WHERE job_id = ?"
NEWEST_RUNS = f"{SELECT_RUNS} ORDER BY created_at DESC, job_id DESC LIMIT ?"
RUNS_AFTER = (
    f"{SELECT_RUNS} WHERE (created_at, job_id) < (?, ?)"
    " ORDER BY created_at DESC, job_id DESC LIMIT ?"
)
PLAN_CHECKPOINT = (
    "SELECT output_json FROM stage_results"
    " WHERE job_id = ? AND stage = 'PLANNING' AND status = 'completed'"
)
# Calls that answered, in order: the labels the comment footer shows.
ANSWERED_MODELS = "SELECT model FROM model_calls WHERE job_id = ? AND outcome = 'ok' ORDER BY rowid"
STAGE_ROWS = (
    "SELECT stage, status, started_at, finished_at, attempt FROM stage_results"
    " WHERE job_id = ? ORDER BY rowid"
)
RUN_ONLY_EVENTS = "SELECT * FROM audit_events WHERE run_id = ? ORDER BY seq"
LATEST_EVENTS = "SELECT * FROM (SELECT * FROM audit_events ORDER BY seq DESC LIMIT ?) ORDER BY seq"
EVENTS_AFTER = "SELECT * FROM audit_events WHERE seq > ? ORDER BY seq LIMIT ?"
LIFECYCLE = ("system.started", "system.stopped")


class RunSummary(FrozenModel):
    run_id: str
    job_key: str
    attempt_no: int
    repo: str
    pr_number: int
    head_sha: str
    state: str
    started_at: str  # the creation time until the run has started
    updated_at: str
    cost_usd: float
    model_label: str
    counts: dict[str, int]


class RunDetail(RunSummary):
    stages: list[dict]
    final_verdicts: list[FinalVerdict]
    actions: list[ActionOutcome]
    decisions: list[dict]


class ReasonBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    reason: str = Field(min_length=1, max_length=MAX_REASON_CHARS)


class _Refused(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _error(refused: _Refused) -> JSONResponse:
    error = {"code": refused.code, "message": refused.message}
    return JSONResponse({"data": None, "error": error}, status_code=refused.status)


def _check_loopback(request: Request) -> None:
    port = request.app.state.settings.port
    if request.headers.get("host") not in {f"{name}:{port}" for name in LOOPBACK_NAMES}:
        raise _Refused(403, "HOST_NOT_ALLOWED", "host is not allowed")
    # The header is the client's claim. With a non-loopback bind, also require a local peer.
    if request.client is None or request.client.host not in LOOPBACK_HOSTS:
        raise _Refused(403, "HOST_NOT_ALLOWED", "only local clients are allowed")


class _LoopbackRoute(APIRoute):
    """Loopback check before the request is parsed, and the API error envelope."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def guarded(request: Request) -> Response:
            try:
                _check_loopback(request)
                return await handle(request)
            except _Refused as refused:
                return _error(refused)
            except RequestValidationError:
                return _error(_Refused(422, "VALIDATION_ERROR", "invalid request parameters"))

        return guarded


router = APIRouter(route_class=_LoopbackRoute)


def _ok(data: object) -> dict:
    return {"data": data, "error": None}


# --- static files


def _static(name: str, media_type: str) -> FileResponse:
    return FileResponse(STATIC_DIR / name, media_type=media_type, headers=STATIC_HEADERS)


@router.get("/")
async def index() -> FileResponse:
    return _static("index.html", "text/html")


@router.get("/app.js")
async def script() -> FileResponse:
    return _static("app.js", "text/javascript")


@router.get("/app.css")
async def stylesheet() -> FileResponse:
    return _static("app.css", "text/css")


# --- read API


def _plan_verdicts(conn: sqlite3.Connection, run_id: str) -> tuple[FinalVerdict, ...]:
    row = conn.execute(PLAN_CHECKPOINT, (run_id,)).fetchone()
    return PlanOutput.model_validate_json(row["output_json"]).final_verdicts if row else ()


def _summary(
    conn: sqlite3.Connection, row: sqlite3.Row, verdicts: tuple[FinalVerdict, ...]
) -> RunSummary:
    run_id = row["job_id"]
    models = dict.fromkeys(r["model"] for r in conn.execute(ANSWERED_MODELS, (run_id,)))
    fields = dict(row)
    fields["run_id"] = fields.pop("job_id")
    fields["started_at"] = fields["started_at"] or fields["created_at"]
    del fields["created_at"]
    counts = Counter(verdict.label.value for verdict in verdicts)
    return RunSummary(**fields, model_label=" / ".join(models) or NO_MODEL, counts=counts)


def _require_run(conn: sqlite3.Connection, run_id: str) -> sqlite3.Row:
    if row := conn.execute(ONE_RUN, (run_id,)).fetchone():
        return row
    raise _Refused(404, "NOT_FOUND", "unknown run")


def _page(conn: sqlite3.Connection, limit: int, cursor: str | None) -> dict:
    """Newest first. The cursor is the last run id of the previous page."""
    wanted = limit + 1  # one extra row says whether another page exists
    if cursor is None:
        rows = conn.execute(NEWEST_RUNS, (wanted,)).fetchall()
    else:
        last = conn.execute(ONE_RUN, (cursor,)).fetchone()
        if last is None:
            raise _Refused(422, "VALIDATION_ERROR", "unknown cursor")
        rows = conn.execute(RUNS_AFTER, (last["created_at"], cursor, wanted)).fetchall()
    has_more = len(rows) > limit
    # ponytail: two queries per listed run; join them if a page ever gets slow.
    runs = [_summary(conn, row, _plan_verdicts(conn, row["job_id"])) for row in rows[:limit]]
    meta = {"cursor": runs[-1].run_id if has_more else None, "has_more": has_more}
    return _ok(runs) | {"meta": meta}


def _events(conn: sqlite3.Connection, query: str, params: tuple) -> list[AuditEvent]:
    return [AuditEvent(**event_record(row)) for row in conn.execute(query, params)]


def _detail(conn: sqlite3.Connection, run_id: str) -> RunDetail:
    row = _require_run(conn, run_id)
    verdicts = _plan_verdicts(conn, run_id)
    summary = _summary(conn, row, verdicts)
    events = _events(conn, RUN_ONLY_EVENTS, (run_id,))
    return RunDetail(
        **summary.model_dump(),
        stages=[dict(row) for row in conn.execute(STAGE_ROWS, (run_id,))],
        final_verdicts=list(verdicts),
        # One `action.outcome` per final outcome, refusals and skips included.
        actions=[ActionOutcome(**e.payload) for e in events if e.type == "action.outcome"],
        decisions=[e.payload for e in events if e.type == "plan.decisions"],
    )


def _run_events(conn: sqlite3.Connection, run_id: str) -> list[AuditEvent]:
    _require_run(conn, run_id)
    return _events(conn, RUN_ONLY_EVENTS, (run_id,))


@router.get("/api/runs")
async def list_runs(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = DEFAULT_PAGE,
    cursor: str | None = None,
) -> dict:
    return await request.app.state.runtime.db.read(partial(_page, limit=limit, cursor=cursor))


@router.get("/api/runs/{run_id}")
async def run_detail(request: Request, run_id: str) -> dict:
    db = request.app.state.runtime.db
    return _ok(await db.read(partial(_detail, run_id=run_id)))


@router.get("/api/runs/{run_id}/events")
async def run_events(request: Request, run_id: str) -> dict:
    db = request.app.state.runtime.db
    return _ok(await db.read(partial(_run_events, run_id=run_id)))


# --- event stream


def _is_stopping(batch: list[AuditEvent]) -> bool:
    lifecycle = [event.type for event in batch if event.type in LIFECYCLE]
    return lifecycle[-1:] == ["system.stopped"]


async def _frames(db) -> AsyncIterator[str]:
    """The last 200 events, then each committed event, whichever process wrote it.

    Polls the table instead of `AuditLog.subscribe`: no queue to leak or overflow. The
    stream ends after `system.stopped`, because an open response would hold up shutdown.
    """
    batch = await db.read(partial(_events, query=LATEST_EVENTS, params=(BACKLOG_EVENTS,)))
    last_seq = 0
    while True:
        for event in batch:
            yield f"event: {event.type}\ndata: {event.model_dump_json()}\n\n"
        if _is_stopping(batch):
            return
        if batch:
            last_seq = batch[-1].seq
        await asyncio.sleep(STREAM_POLL_S)
        after = (last_seq, BACKLOG_EVENTS)
        batch = await db.read(partial(_events, query=EVENTS_AFTER, params=after))


@router.get("/api/stream")
async def stream(request: Request) -> StreamingResponse:
    return StreamingResponse(
        _frames(request.app.state.runtime.db),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )


# --- control


def _authorize(request: Request) -> None:
    """Constant-time Bearer check; without a strong configured token the routes are off."""
    secret = request.app.state.settings.admin_token
    expected = secret.get_secret_value() if secret else ""
    header = request.headers.get("authorization", "")
    given = header.removeprefix(BEARER) if header.startswith(BEARER) else ""
    matches = hmac.compare_digest(expected.encode(), given.encode())
    if len(expected) < MIN_ADMIN_TOKEN_CHARS or not matches:
        raise _Refused(401, "UNAUTHORIZED", "a valid admin token is required")


async def _reason(request: Request) -> str:
    """Authentication first, so a stranger's body is never read."""
    _authorize(request)
    try:
        return ReasonBody.model_validate_json(await request.body()).reason
    except ValidationError as err:
        message = f"body must be {{reason: 1 to {MAX_REASON_CHARS} characters}}"
        raise _Refused(422, "VALIDATION_ERROR", message) from err


@router.get("/api/control")
async def control_state(request: Request) -> dict:
    return _ok(await request.app.state.runtime.control.get())


@router.post("/api/control/kill")
async def kill(request: Request) -> dict:
    reason = await _reason(request)
    runtime = request.app.state.runtime
    await runtime.killswitch.engage(reason, "operator")
    return _ok(await runtime.control.get())


@router.post("/api/control/resume")
async def resume(request: Request) -> dict:
    reason = await _reason(request)
    return _ok(await request.app.state.runtime.killswitch.release(reason, "operator"))
