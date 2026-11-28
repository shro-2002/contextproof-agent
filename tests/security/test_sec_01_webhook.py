"""SEC-01 forged webhook, plus the ingress cases of SEC-02 (duplicates) and SEC-14 (size)."""

import hashlib
import hmac
import logging
from dataclasses import replace

import httpx
import pytest

from contextproof_agent.config import load_settings
from contextproof_agent.runtime.wiring import Runtime, build_runtime
from contextproof_agent.server.app import create_app
from tests.helpers.builders import SECRET, make_snapshot, signed_headers, webhook_body
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider
from tests.helpers.store import drive

SIX_MB = 6 * 1024 * 1024
TABLES = ("deliveries", "jobs", "stage_results", "model_calls", "actions", "audit_events")
GOOD = signed_headers(webhook_body())["X-Hub-Signature-256"]
SHA1 = "sha1=" + hmac.new(SECRET.encode(), webhook_body(), hashlib.sha1).hexdigest()
FORGED = {
    "missing": None,
    "empty": "",
    "wrong-secret": signed_headers(webhook_body(), secret="wrong" * 8)["X-Hub-Signature-256"],
    "other-body": signed_headers(webhook_body(action="synchronize"))["X-Hub-Signature-256"],
    "no-prefix": GOOD.removeprefix("sha256="),
    "sha1": SHA1,
    "truncated": GOOD[:-1],
    "extended": GOOD + "0",
    "uppercase": GOOD.upper(),
    "non-ascii": "sha256=é",
}


@pytest.fixture
def runtime(tmp_path):
    settings = load_settings(
        {"GITHUB_WEBHOOK_SECRET": SECRET, "CPA_DB_PATH": str(tmp_path / "sec01.db")}
    )
    built = build_runtime(settings, forge=FakeForge(make_snapshot()), provider=ScriptedProvider())
    yield built
    built.close()


@pytest.fixture
async def client(runtime):
    transport = httpx.ASGITransport(app=create_app(runtime.settings, runtime))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787") as opened:
        yield opened


async def post(client, body: bytes, delivery: str = "d-1") -> httpx.Response:
    headers = signed_headers(body) | {"X-GitHub-Delivery": delivery}
    return await client.post("/webhooks/github", content=body, headers=headers)


async def written(runtime: Runtime) -> dict[str, int]:
    def count(conn):
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}

    return await runtime.db.read(count)


@pytest.mark.parametrize("signature", list(FORGED.values()), ids=list(FORGED))
async def test_sec_01_forged_signature_401_writes_nothing(runtime, client, signature):
    headers = signed_headers(webhook_body())
    del headers["X-Hub-Signature-256"]
    if signature is not None:
        headers["X-Hub-Signature-256"] = signature.encode("latin-1")

    response = await client.post("/webhooks/github", content=webhook_body(), headers=headers)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_SIGNATURE"
    assert await written(runtime) == dict.fromkeys(TABLES, 0)
    assert runtime.audit.events == []


@pytest.mark.parametrize("body", [b"{not json", b"[" * 100_000, b'{"action":"closed"}'])
async def test_sec_01_signature_checked_before_parsing(client, body):
    response = await client.post("/webhooks/github", content=body)

    assert response.status_code == 401


async def test_sec_01_forged_push_event_is_not_recorded(runtime, client):
    headers = {"X-GitHub-Event": "push", "X-Hub-Signature-256": "sha256=00"}

    response = await client.post("/webhooks/github", content=b"{}", headers=headers)

    assert response.status_code == 401
    assert await written(runtime) == dict.fromkeys(TABLES, 0)


@pytest.mark.parametrize(
    "name", [b"someone/else", b"local/demo-repo2", b"Local/Demo-Repo", b"local/demo"]
)
async def test_sec_01_unlisted_or_lookalike_repo_403_no_job(runtime, client, name):
    response = await post(client, webhook_body().replace(b"local/demo-repo", name))

    assert response.status_code == 403
    counts = await written(runtime)
    assert (counts["jobs"], counts["deliveries"]) == (0, 1)


async def test_sec_01_reused_delivery_id_cannot_retry_a_delisted_repo(runtime, client):
    """The allowlist applies to the job that would run, not only to the payload that was sent."""
    first = (await post(client, webhook_body())).json()["data"]["job_id"]
    await drive(runtime.jobs, first, "SNAPSHOTTING", "FAILED")
    settings = runtime.settings.model_copy(update={"repo_allowlist": ("local/other",)})
    narrowed = create_app(settings, replace(runtime, settings=settings))
    other = webhook_body().replace(b"local/demo-repo", b"local/other")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=narrowed), base_url="http://127.0.0.1:8787"
    ) as second_client:
        response = await post(second_client, other)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "REPO_NOT_ALLOWED"
    counts = await written(runtime)
    assert (counts["jobs"], counts["deliveries"]) == (1, 1)
    assert runtime.audit.events[-1].payload["outcome"] == "rejected"


async def test_sec_01_rejection_log_has_no_request_content(client, caplog):
    caplog.set_level(logging.DEBUG, logger="contextproof_agent")
    marker = "ZZ-ATTACKER-MARKER"
    headers = {"X-Hub-Signature-256": f"sha256={marker}", "X-GitHub-Delivery": marker}

    await client.post("/webhooks/github", content=marker.encode(), headers=headers)

    assert caplog.records
    assert marker not in caplog.text
    assert SECRET not in caplog.text


async def test_sec_02_same_delivery_twice_one_job(runtime, client):
    await post(client, webhook_body())
    second = await post(client, webhook_body())

    assert second.json()["data"]["duplicate"] is True
    assert (await written(runtime))["jobs"] == 1


async def test_sec_02_new_delivery_same_head_absorbed(runtime, client):
    first = await post(client, webhook_body(), "d-1")
    second = await post(client, webhook_body(action="synchronize"), "d-2")

    assert second.json()["data"] == {"job_id": first.json()["data"]["job_id"], "duplicate": True}
    counts = await written(runtime)
    assert (counts["jobs"], counts["deliveries"]) == (1, 2)


async def test_sec_02_redelivery_after_done_absorbed(runtime, client):
    job_id = (await post(client, webhook_body(), "d-1")).json()["data"]["job_id"]
    await drive(
        runtime.jobs, job_id, "SNAPSHOTTING", "EXTRACTING", "EVIDENCE", "CLASSIFYING",
        "VERIFYING", "PLANNING", "ACTING", "REPORTING", "DONE",
    )  # fmt: skip

    again = await post(client, webhook_body(), "d-2")

    assert again.json()["data"] == {"job_id": job_id, "duplicate": True}
    assert (await written(runtime))["jobs"] == 1


async def test_sec_02_redelivery_after_failed_creates_attempt_2(runtime, client):
    first = (await post(client, webhook_body(), "d-1")).json()["data"]["job_id"]
    await drive(runtime.jobs, first, "SNAPSHOTTING", "FAILED")

    again = (await post(client, webhook_body(), "d-2")).json()["data"]

    assert again["duplicate"] is False
    job = await runtime.jobs.get(again["job_id"])
    assert (job.attempt_no, job.state) == (2, "QUEUED")


async def test_sec_02_own_repair_pr_creates_no_job(runtime, client):
    body = webhook_body().replace(b"feature/rename-script", b"contextproof/repair/pr-7-abc1234")

    response = await post(client, body)

    assert response.status_code == 204
    assert (await written(runtime))["jobs"] == 0


@pytest.mark.parametrize("signed", [True, False], ids=["signed", "unsigned"])
async def test_sec_14_six_mb_body_413_writes_nothing(runtime, client, signed):
    body = b" " * SIX_MB
    headers = signed_headers(body) if signed else {}

    response = await client.post("/webhooks/github", content=body, headers=headers)

    assert response.status_code == 413
    assert await written(runtime) == dict.fromkeys(TABLES, 0)
