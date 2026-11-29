"""WP-12 dashboard: static files, read routes and the event stream."""

import asyncio
import json
import re
import socket
from pathlib import Path

import httpx
import pytest
import uvicorn

from contextproof_agent import server
from contextproof_agent.config import load_settings
from contextproof_agent.runtime.wiring import build_runtime
from contextproof_agent.server.app import create_app
from tests.helpers.builders import SECRET, make_snapshot, make_trigger, webhook_body
from tests.helpers.fake_forge import FakeForge
from tests.helpers.ingress import deliver
from tests.helpers.scripted_provider import ScriptedProvider

STATIC = Path(server.__file__).parent / "static"
CSP = "default-src 'self'"
DEADLINE_S = 20
BACKLOG = 200
SUMMARY_KEYS = {
    "run_id", "job_key", "attempt_no", "repo", "pr_number", "head_sha", "state",
    "started_at", "updated_at", "cost_usd", "model_label", "counts",
}  # fmt: skip
DETAIL_KEYS = SUMMARY_KEYS | {"stages", "final_verdicts", "actions", "decisions"}
# DATA_ARCHITECTURE section 4 and AGENT_STATE_MACHINE section 8: the page listens by name.
EVENT_TYPES = (
    "system.started", "system.stopped", "delivery.received", "snapshot.taken",
    "entries.extracted", "evidence.collected", "policy.loaded", "policy.guard_finding",
    "model.request", "model.response", "model.price_unknown", "model.price_configured",
    "model.usage_invalid", "verdict.final", "repair.validated", "plan.decisions",
    "injection.observed", "action.proposed", "action.pending", "action.outcome",
    "egress.blocked", "control.kill_engaged", "control.kill_released", "budget.exceeded",
    "run.created", "run.stage_started", "run.stage_completed", "run.stage_failed",
    "run.retry_scheduled", "run.degraded", "run.superseded", "run.halted", "run.failed",
    "run.done", "run.skipped", "run.recovered", "run.attempt_limit",
)  # fmt: skip


class RecordedProvider(ScriptedProvider):
    """Answers as the replay provider labels them: free, "replay of <model>"."""

    name = "replay"

    def _usage(self, model: str):
        usage = super()._usage(model)
        return usage.model_copy(update={"model": f"replay of {model}"})


def make_runtime(tmp_path, provider=None, **env):
    base = {
        "GITHUB_WEBHOOK_SECRET": SECRET,
        "CPA_DB_PATH": str(tmp_path / "dashboard.db"),
        "CPA_ACTION_GRACE_MS": "0",
    }
    return build_runtime(
        load_settings(base | env),
        forge=FakeForge(make_snapshot()),
        provider=provider or ScriptedProvider(),
    )


def client_for(runtime) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=create_app(runtime.settings, runtime))
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787")


@pytest.fixture
def runtime(tmp_path):
    built = make_runtime(tmp_path)
    yield built
    built.close()


@pytest.fixture
async def client(runtime):
    async with client_for(runtime) as opened:
        yield opened


async def queued_run(client, number: int = 7) -> str:
    body = webhook_body(make_trigger(pr_number=number))
    response = await deliver(client, body, delivery=f"d-{number}")
    assert response.status_code == 202, response.text
    return response.json()["data"]["job_id"]


async def append_events(runtime, count: int, kind: str = "test.event") -> None:
    def op(conn):
        for number in range(count):
            runtime.audit.append_in(conn, "system", kind, {"n": number})

    await runtime.db.write(op)


# --- static files


@pytest.mark.parametrize(
    ("path", "content_type"),
    [("/", "text/html"), ("/app.js", "text/javascript"), ("/app.css", "text/css")],
)
async def test_csp_header_present(client, path, content_type):
    response = await client.get(path)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith(content_type)
    assert response.headers["content-security-policy"] == CSP
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"


async def test_dashboard_no_inline_script(client):
    page = (await client.get("/")).text
    script = (await client.get("/app.js")).text

    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", page, re.IGNORECASE | re.DOTALL)
    assert scripts, "the page loads app.js"
    assert all('src="/app.js"' in attrs and not body.strip() for attrs, body in scripts)
    assert not re.search(r"<[^>]*\son[a-z]+\s*=", page, re.IGNORECASE)
    assert not re.search(r"<style\b|\sstyle\s*=", page, re.IGNORECASE)
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert sink not in script
    assert not re.search(r"setAttribute\(\s*[\"'](on|style|href|src)", script)


@pytest.mark.parametrize("name", ["index.html", "app.js", "app.css"])
def test_page_needs_no_other_host(name):
    text = (STATIC / name).read_text(encoding="utf-8")

    assert not re.search(r"https?://|@import|url\(\s*[\"']?//", text)


def test_page_listens_for_every_documented_event():
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    listened = set(re.findall(r"[a-z]+\.[a-z_]+", script))

    assert not set(EVENT_TYPES) - listened


# --- run list and detail


async def test_runs_empty(client):
    response = await client.get("/api/runs")

    assert response.json() == {
        "data": [],
        "error": None,
        "meta": {"cursor": None, "has_more": False},
    }


async def test_runs_pagination_cursor(client):
    created = [await queued_run(client, number) for number in (1, 2, 3, 4, 5)]
    seen, cursor, pages = [], None, 0

    while True:
        params = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        body = (await client.get("/api/runs", params=params)).json()
        seen += [run["run_id"] for run in body["data"]]
        pages += 1
        if not body["meta"]["has_more"]:
            assert body["meta"]["cursor"] is None
            break
        cursor = body["meta"]["cursor"]

    assert pages == 3
    assert sorted(seen) == sorted(created) and len(seen) == len(set(seen))
    everything = (await client.get("/api/runs")).json()["data"]
    assert [run["run_id"] for run in everything] == seen


async def test_runs_newest_first(runtime, client):
    ticks = iter(f"2026-11-29T10:00:{second:02d}Z" for second in range(60))
    runtime.db.now = lambda: next(ticks)
    first, second = await queued_run(client, 1), await queued_run(client, 2)

    listed = (await client.get("/api/runs")).json()["data"]

    assert [run["run_id"] for run in listed] == [second, first]


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "limit=abc", "cursor=run_unknown"])
async def test_runs_bad_query_422(client, query):
    response = await client.get(f"/api/runs?{query}")

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_queued_run_summary(runtime, client):
    run_id = await queued_run(client)
    job = await runtime.jobs.get(run_id)

    run = (await client.get("/api/runs")).json()["data"][0]

    assert set(run) == SUMMARY_KEYS
    assert (run["run_id"], run["state"], run["pr_number"]) == (run_id, "QUEUED", 7)
    assert (run["head_sha"], run["job_key"]) == (job.trigger.head_sha, job.job_key)
    assert run["started_at"] == job.created_at  # not started yet
    assert (run["model_label"], run["counts"], run["cost_usd"]) == ("no model call", {}, 0.0)


async def test_run_detail_after_done(runtime, client):
    run_id = await queued_run(client)
    await runtime.worker.run_once()

    body = (await client.get(f"/api/runs/{run_id}")).json()

    assert body["error"] is None
    run = body["data"]
    assert set(run) == DETAIL_KEYS
    assert run["state"] == "DONE"
    stages = [stage["stage"] for stage in run["stages"]]
    assert stages[0] == "SNAPSHOTTING" and stages[-1] == "REPORTING"
    assert set(run["stages"][0]) == {"stage", "status", "started_at", "finished_at", "attempt"}
    assert sum(run["counts"].values()) == len(run["final_verdicts"]) > 0
    assert [a["status"] for a in run["actions"]] == ["executed"] * len(run["actions"])
    assert run["actions"][-1]["action_type"] == "set_status"
    settings = runtime.settings
    assert run["model_label"] == f"{settings.classifier_model} / {settings.verifier_model}"
    assert run == (await client.get(f"/api/runs/{run_id}")).json()["data"]


async def test_run_events_only_of_that_run(runtime, client):
    first = await queued_run(client, 1)
    await runtime.worker.run_once()
    second = await queued_run(client, 2)

    found = (await client.get(f"/api/runs/{first}/events")).json()["data"]

    assert found and {event["run_id"] for event in found} == {first}
    assert [e["seq"] for e in found] == sorted(e["seq"] for e in found)
    assert set(found[0]) == {"seq", "run_id", "ts", "actor", "type", "payload", "prev_hash", "hash"}
    assert (await client.get(f"/api/runs/{second}/events")).json()["data"] == []


@pytest.mark.parametrize("path", ["/api/runs/run_unknown", "/api/runs/run_unknown/events"])
async def test_unknown_run_404(client, path):
    response = await client.get(path)

    assert response.status_code == 404
    assert response.json() == {
        "data": None,
        "error": {"code": "NOT_FOUND", "message": "unknown run"},
    }


async def test_replay_run_labelled_in_dashboard(tmp_path):
    built = make_runtime(tmp_path, RecordedProvider())
    try:
        async with client_for(built) as client:
            run_id = await queued_run(client)
            await built.worker.run_once()
            run = (await client.get(f"/api/runs/{run_id}")).json()["data"]
            page = (await client.get("/app.js")).text
        settings = built.settings
        assert run["model_label"] == (
            f"replay of {settings.classifier_model} / replay of {settings.verifier_model}"
        )
        assert run["cost_usd"] == 0.0
        assert "model_label" in page and "cost_usd" in page
    finally:
        built.close()


async def test_decision_record_view_shows_refusal(runtime, client):
    """The planner's `plan.decisions` event (DATA section 4) reaches the page unchanged."""
    run_id = await queued_run(client)
    record = {
        "considered": ["e1", "e2"],
        "dropped_cap": 0,
        "repairs_built": ["e1"],
        "repairs_rejected": [{"entry_id": "e2", "failed_rules": ["R4"]}],
        "proposals": ["create_repair_branch"],
    }
    await runtime.audit.append("policy", "plan.decisions", record, run_id)

    run = (await client.get(f"/api/runs/{run_id}")).json()["data"]
    page = (await client.get("/app.js")).text

    assert run["decisions"] == [record]
    assert run["decisions"][0]["repairs_rejected"][0]["failed_rules"] == ["R4"]
    for key in record:
        assert key in page, f"the page does not render {key}"
    assert "failed_rules" in page


# --- event stream


@pytest.fixture
async def live(tmp_path):
    """A real server: the ASGI test transport cannot read an endless response."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    built = make_runtime(tmp_path, CPA_PORT=str(port))
    app = create_app(built.settings, built)
    running = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off"))
    task = asyncio.create_task(running.serve(sockets=[listener]))
    async with asyncio.timeout(DEADLINE_S):
        while not running.started:
            await asyncio.sleep(0.01)
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
            yield built, client, running, task
    finally:
        running.should_exit = True
        running.force_exit = True
        await asyncio.wait_for(task, DEADLINE_S)
        listener.close()
        built.close()


async def frames(lines):
    """(event name, decoded data) pairs from an event-stream line iterator."""
    name = None
    async for line in lines:
        if line.startswith("event: "):
            name = line.removeprefix("event: ")
        elif line.startswith("data: "):
            yield name, json.loads(line.removeprefix("data: "))


async def test_stream_initial_backlog_200(live):
    runtime, client, _, _ = live
    await append_events(runtime, 300)
    stored = runtime.audit.events

    async with asyncio.timeout(DEADLINE_S), client.stream("GET", "/api/stream") as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        reader = frames(response.aiter_lines())
        first = [await anext(reader) for _ in range(BACKLOG)]
        await runtime.audit.append("system", "test.live", {"n": "live"})
        following = await anext(reader)

    assert [data["seq"] for _, data in first] == [e.seq for e in stored[-BACKLOG:]]
    assert first[0][0] == "test.event"
    assert first[-1][1] == stored[-1].model_dump(mode="json")
    # Nothing between the backlog and the first live event.
    assert following[0] == "test.live"
    assert following[1]["seq"] == stored[-1].seq + 1


async def test_stream_delivers_events_of_another_process(live):
    """A CLI kill writes the database directly (ADR-017); the stream still shows it."""
    runtime, client, _, _ = live
    other = build_runtime(
        runtime.settings, forge=FakeForge(make_snapshot()), provider=ScriptedProvider()
    )
    try:
        async with asyncio.timeout(DEADLINE_S), client.stream("GET", "/api/stream") as response:
            reader = frames(response.aiter_lines())
            await other.killswitch.engage("from the cli", "operator")
            while (found := await anext(reader))[0] != "control.kill_engaged":
                pass
        assert found[1]["payload"]["reason"] == "from the cli"
    finally:
        other.close()


async def test_open_stream_does_not_block_shutdown(live):
    runtime, client, running, task = live
    await append_events(runtime, 1)

    async with asyncio.timeout(DEADLINE_S), client.stream("GET", "/api/stream") as response:
        reader = frames(response.aiter_lines())
        await anext(reader)
        running.should_exit = True
        # What the worker writes as it stops (ASM section 6).
        await runtime.audit.append("system", "system.stopped", {})
        rest = [name async for name, _ in reader]
        await asyncio.shield(task)

    assert rest == ["system.stopped"]
    assert task.done()


async def test_stream_after_restart_stays_open(live):
    runtime, client, _, _ = live
    await append_events(runtime, 1, "system.stopped")
    await append_events(runtime, 1, "system.started")

    async with asyncio.timeout(DEADLINE_S), client.stream("GET", "/api/stream") as response:
        reader = frames(response.aiter_lines())
        names = [(await anext(reader))[0] for _ in range(2)]
        await runtime.audit.append("system", "test.live", {})
        names.append((await anext(reader))[0])

    assert names == ["system.stopped", "system.started", "test.live"]
