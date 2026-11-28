"""Permanent gate (QG G2a): signed webhook to repair PR, comment and statuses."""

import httpx
import pytest

from contextproof_agent.config import load_settings
from contextproof_agent.runtime.wiring import Runtime, build_runtime
from contextproof_agent.server.app import create_app
from tests.helpers.builders import SECRET, make_snapshot, signed_headers, webhook_body
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider

TERMINAL = {"DONE", "FAILED", "HALTED", "SKIPPED", "SUPERSEDED"}
MAX_WORKER_PASSES = 5
EXPECTED_WRITES = [
    "create_repair_branch",
    "open_pull_request",
    "upsert_comment",
    "set_status",
    "set_status",
]


@pytest.fixture
def runtime(tmp_path):
    settings = load_settings(
        {"GITHUB_WEBHOOK_SECRET": SECRET, "CPA_DB_PATH": str(tmp_path / "skeleton.db")}
    )
    built = build_runtime(settings, forge=FakeForge(make_snapshot()), provider=ScriptedProvider())
    yield built
    built.close()


async def post_webhook(runtime: Runtime, body: bytes, headers: dict[str, str]) -> httpx.Response:
    transport = httpx.ASGITransport(app=create_app(runtime.settings, runtime))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787") as client:
        return await client.post("/webhooks/github", content=body, headers=headers)


async def run_until_terminal(runtime: Runtime, job_id: str) -> str:
    for _ in range(MAX_WORKER_PASSES):
        await runtime.worker.run_once()
        job = await runtime.jobs.get(job_id)
        if job.state in TERMINAL:
            break
    return job.state


async def test_skeleton_e2e_signed_webhook_to_fake_repair_pr(runtime):
    body = webhook_body()
    response = await post_webhook(runtime, body, signed_headers(body))

    assert response.status_code == 202
    assert response.json()["data"]["duplicate"] is False
    job_id = response.json()["data"]["job_id"]
    assert await run_until_terminal(runtime, job_id) == "DONE"

    writes = runtime.forge.writes
    assert [name for name, _ in writes] == EXPECTED_WRITES
    assert writes[0][1]["branch"] == "contextproof/repair/pr-7-bbbbbbb"
    assert writes[2][1]["body"].startswith("<!-- contextproof:summary -->")
    assert [args["context"] for _, args in writes[3:]] == [
        "contextproof/memory",
        "contextproof/policy-guard",
    ]
    outcomes = [e for e in runtime.audit.events if e.type == "action.outcome"]
    assert [e.payload["status"] for e in outcomes] == ["executed"] * len(EXPECTED_WRITES)
    assert not await runtime.worker.run_once()


async def test_skeleton_redelivery_is_absorbed(runtime):
    body = webhook_body()
    first = await post_webhook(runtime, body, signed_headers(body))
    second = await post_webhook(runtime, body, signed_headers(body))

    assert second.json()["data"] == {"job_id": first.json()["data"]["job_id"], "duplicate": True}


async def test_skeleton_bad_signature_401_no_job(runtime):
    body = webhook_body()
    response = await post_webhook(runtime, body, signed_headers(body, secret="wrong" * 8))

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_SIGNATURE"
    assert await runtime.jobs.non_terminal() == []
    assert runtime.forge.writes == []


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [(b"{not json", 400, "MALFORMED_PAYLOAD"), (b'{"action":"opened"}', 400, "MALFORMED_PAYLOAD")],
)
async def test_skeleton_malformed_signed_payload_400(runtime, body, status, code):
    response = await post_webhook(runtime, body, signed_headers(body))

    assert (response.status_code, response.json()["error"]["code"]) == (status, code)


async def test_skeleton_unlisted_repo_403_no_job(runtime):
    body = webhook_body().replace(b"local/demo-repo", b"someone/else")
    response = await post_webhook(runtime, body, signed_headers(body))

    assert response.status_code == 403
    assert await runtime.jobs.non_terminal() == []
