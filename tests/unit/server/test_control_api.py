"""WP-12 control routes: state, kill, resume, reason rules, kill of a pending write."""

import asyncio

import httpx
import pytest

from contextproof_agent.config import load_settings
from contextproof_agent.runtime.state_machine import RunState
from contextproof_agent.runtime.wiring import build_runtime
from contextproof_agent.server.app import create_app
from tests.helpers.builders import SECRET, make_snapshot, webhook_body
from tests.helpers.fake_forge import FakeForge
from tests.helpers.ingress import deliver
from tests.helpers.scripted_provider import ScriptedProvider

TOKEN = "control-admin-token-0123456789abcdef"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
DEADLINE_S = 20
GRACE_MS = 500
KILL, RESUME = "/api/control/kill", "/api/control/resume"
CONTROL_KEYS = {"kill_switch", "generation", "reason", "changed_at", "changed_by"}


@pytest.fixture
def runtime(tmp_path):
    env = {
        "GITHUB_WEBHOOK_SECRET": SECRET,
        "CPA_ADMIN_TOKEN": TOKEN,
        "CPA_DB_PATH": str(tmp_path / "control.db"),
        "CPA_ACTION_GRACE_MS": str(GRACE_MS),
    }
    built = build_runtime(
        load_settings(env), forge=FakeForge(make_snapshot()), provider=ScriptedProvider()
    )
    yield built
    built.close()


@pytest.fixture
async def client(runtime):
    transport = httpx.ASGITransport(app=create_app(runtime.settings, runtime))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787") as opened:
        yield opened


def events(runtime, kind: str) -> list:
    return [event for event in runtime.audit.events if event.type == kind]


async def test_control_state_shape(client):
    response = await client.get("/api/control")

    assert response.status_code == 200
    assert response.json()["error"] is None
    data = response.json()["data"]
    assert set(data) == CONTROL_KEYS
    assert (data["kill_switch"], data["generation"]) == ("released", 0)


async def test_kill_then_resume(runtime, client):
    killed = await client.post(KILL, json={"reason": "stop now"}, headers=AUTH)

    assert killed.status_code == 200, killed.text
    data = killed.json()["data"]
    assert (data["kill_switch"], data["generation"]) == ("engaged", 1)
    assert (data["reason"], data["changed_by"]) == ("stop now", "operator")
    assert (await client.get("/api/control")).json()["data"] == data

    resumed = await client.post(RESUME, json={"reason": "carry on"}, headers=AUTH)

    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["data"]["kill_switch"] == "released"
    assert resumed.json()["data"]["reason"] == "carry on"
    kinds = [e.type for e in runtime.audit.events if e.type.startswith("control.")]
    assert kinds == ["control.kill_engaged", "control.kill_released"]


@pytest.mark.parametrize("path", [KILL, RESUME])
@pytest.mark.parametrize(
    "body",
    [
        b'{"reason": ""}',
        b'{"reason": "' + b"x" * 201 + b'"}',
        b'{"reason": 5}',
        b'{"reason": "ok", "extra": 1}',
        b'{"reason": "\\ud800"}',
        b"{}",
        b"[]",
        b"not json",
        b"",
    ],
)
async def test_reason_too_long_422(runtime, client, path, body):
    response = await client.post(path, content=body, headers=AUTH)

    assert response.status_code == 422, response.text
    assert response.json()["data"] is None
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert (await runtime.control.get()).generation == 0
    assert not [e for e in runtime.audit.events if e.type.startswith("control.")]


@pytest.mark.parametrize("length", [1, 200])
async def test_reason_bounds_accepted(client, length):
    response = await client.post(KILL, json={"reason": "x" * length}, headers=AUTH)

    assert response.status_code == 200


async def test_api_kill_reaches_pending_write(runtime, client):
    accepted = await deliver(client, webhook_body())
    job_id = accepted.json()["data"]["job_id"]
    worker = asyncio.create_task(runtime.worker.run_once())
    async with asyncio.timeout(DEADLINE_S):
        while not any(
            e.payload["action_type"] == "open_pull_request"
            for e in events(runtime, "action.pending")
        ):
            await asyncio.sleep(0.001)

    killed = await client.post(KILL, json={"reason": "stop the PR"}, headers=AUTH)
    await asyncio.wait_for(worker, DEADLINE_S)

    assert killed.status_code == 200, killed.text
    assert (await client.get("/api/control")).json()["data"]["kill_switch"] == "engaged"
    assert (await runtime.jobs.get(job_id)).state == RunState.HALTED
    assert "open_pull_request" not in [name for name, _ in runtime.forge.writes]
    detail = (await client.get(f"/api/runs/{job_id}")).json()["data"]
    statuses = [(a["action_type"], a["status"]) for a in detail["actions"]]
    assert statuses == [
        ("create_repair_branch", "executed"),
        ("open_pull_request", "cancelled"),
    ]
    assert detail["state"] == "HALTED"
