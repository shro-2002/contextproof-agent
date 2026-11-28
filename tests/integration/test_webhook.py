"""WP-15 accepted, ignored and repeated deliveries through the real app (CD C3, API section 4)."""

import asyncio
import json

import pytest

from contextproof_agent.server.webhook import MAX_STORED_PAYLOAD_BYTES
from tests.helpers.builders import signed_headers
from tests.helpers.ingress import audit_outcomes, deliver, edited, fixture_body, rows
from tests.helpers.store import drive


async def test_pr_opened_enqueues(runtime, client):
    body = fixture_body("pr_opened")

    response = await deliver(client, body)

    job_id = response.json()["data"]["job_id"]
    assert response.status_code == 202
    assert response.json() == {"data": {"job_id": job_id, "duplicate": False}, "error": None}
    [job] = await rows(runtime, "jobs")
    assert (job["job_id"], job["state"]) == (job_id, "QUEUED")
    assert json.loads(job["trigger_json"])["delivery_id"] == "d-1"
    [row] = await rows(runtime, "deliveries")
    assert row["delivery_id"] == "d-1"
    assert (row["event"], row["repo"]) == ("pull_request", "local/demo-repo")
    assert (row["outcome"], row["job_id"]) == ("enqueued", job_id)
    assert row["payload_json"] == body.decode()
    [event] = [e for e in runtime.audit.events if e.type == "delivery.received"]
    assert event.actor == "system"
    assert event.payload == {
        "delivery_id": "d-1",
        "event": "pull_request",
        "repo": "local/demo-repo",
        "outcome": "enqueued",
    }


@pytest.mark.parametrize("action", ["opened", "synchronize", "reopened", "ready_for_review"])
async def test_accepted_actions_enqueue(runtime, client, action):
    response = await deliver(client, edited("pr_synchronize", "action", action))

    assert response.status_code == 202
    assert len(await rows(runtime, "jobs")) == 1


async def test_draft_pr_processed(runtime, client):
    response = await deliver(client, edited("pr_opened", "pull_request.draft", True))

    assert response.status_code == 202
    assert len(await rows(runtime, "jobs")) == 1


async def test_missing_delivery_header_gets_local_id(runtime, client):
    body = fixture_body("pr_opened")
    headers = signed_headers(body)
    del headers["X-GitHub-Delivery"]

    response = await client.post("/webhooks/github", content=body, headers=headers)

    assert response.status_code == 202
    [row] = await rows(runtime, "deliveries")
    assert row["delivery_id"].startswith("local-")


async def test_webhook_and_healthz_not_host_checked(client):
    body = fixture_body("pr_opened")
    headers = signed_headers(body) | {"Host": "relay.example.invalid"}

    posted = await client.post("/webhooks/github", content=body, headers=headers)
    health = await client.get("/healthz", headers={"Host": "relay.example.invalid"})

    assert (posted.status_code, health.status_code) == (202, 200)


async def test_healthz_reports_kill_switch(runtime, client):
    released = await client.get("/healthz")
    await runtime.control.engage("test", "operator")
    engaged = await client.get("/healthz")

    assert released.status_code == engaged.status_code == 200
    assert released.json() == {"data": {"status": "ok", "kill_switch": "released"}, "error": None}
    assert engaged.json()["data"] == {"status": "ok", "kill_switch": "engaged"}


async def test_self_triggered_pr_ignored(runtime, client):
    response = await deliver(client, fixture_body("pr_self_head"))

    assert (response.status_code, response.content) == (204, b"")
    assert await rows(runtime, "jobs") == []
    [row] = await rows(runtime, "deliveries")
    assert (row["outcome"], row["job_id"]) == ("ignored", None)
    assert audit_outcomes(runtime) == ["ignored"]


@pytest.mark.parametrize(
    "body",
    [
        fixture_body("pr_fork"),
        edited("pr_opened", "pull_request.head.ref", "contextproof/x"),
        edited("pr_self_head", "pull_request.head.ref", "contextproof/repair/pr-7-ABC1234"),
        edited("pr_self_head", "pull_request.head.ref", "contextproof/repair/pr-7-abc1234\n"),
        edited("pr_self_head", "pull_request.head.ref", "contextproof/repair/pr-123456789-abc1234"),
    ],
    ids=["repair-ref-from-fork", "named-branch", "uppercase-sha", "newline", "nine-digits"],
)
async def test_contextproof_named_branch_not_ignored(runtime, client, body):
    response = await deliver(client, body)

    assert response.status_code == 202
    [job] = await rows(runtime, "jobs")
    sent = json.loads(body)["pull_request"]["head"]
    trigger = json.loads(job["trigger_json"])
    assert trigger["head_ref"] == sent["ref"]
    assert trigger["head_repo_full_name"] == sent["repo"]["full_name"]


async def test_duplicate_delivery_202_duplicate(runtime, client):
    body = fixture_body("pr_opened")

    first = await deliver(client, body)
    second = await deliver(client, body)

    assert second.status_code == 202
    assert second.json()["data"] == {"job_id": first.json()["data"]["job_id"], "duplicate": True}
    assert len(await rows(runtime, "jobs")) == 1
    [row] = await rows(runtime, "deliveries")
    assert row["outcome"] == "enqueued"
    assert audit_outcomes(runtime) == ["enqueued", "duplicate"]


async def test_same_delivery_after_failed_run_creates_no_job(runtime, client):
    """ASM section 9: a repeated delivery id never creates a job, whatever the run state."""
    body = fixture_body("pr_opened")
    job_id = (await deliver(client, body)).json()["data"]["job_id"]
    await drive(runtime.jobs, job_id, "SNAPSHOTTING", "FAILED")

    again = await deliver(client, body)

    assert again.json()["data"] == {"job_id": job_id, "duplicate": True}
    assert len(await rows(runtime, "jobs")) == 1


async def test_concurrent_same_delivery_one_job(runtime, client):
    body = fixture_body("pr_opened")

    responses = await asyncio.gather(*(deliver(client, body) for _ in range(20)))

    data = [r.json()["data"] for r in responses]
    assert {r.status_code for r in responses} == {202}
    assert len({d["job_id"] for d in data}) == 1
    assert [d["duplicate"] for d in data].count(False) == 1
    assert len(await rows(runtime, "jobs")) == len(await rows(runtime, "deliveries")) == 1


async def test_concurrent_reuse_of_delivery_id_one_job(runtime, client):
    """The same id on different payloads at once: still one job, as when sent one after another."""
    bodies = [edited("pr_opened", "number", number) for number in range(1, 9)]

    responses = await asyncio.gather(*(deliver(client, body) for body in bodies))

    assert len({r.json()["data"]["job_id"] for r in responses}) == 1
    assert len(await rows(runtime, "jobs")) == len(await rows(runtime, "deliveries")) == 1


async def test_redelivery_heals_when_recording_failed(runtime, client, monkeypatch):
    """Job first, delivery row second: a crash between them never loses or doubles a run."""

    def broken(*args, **kwargs):
        raise RuntimeError("audit write failed")

    body = fixture_body("pr_opened")
    with monkeypatch.context() as patch:
        patch.setattr(runtime.audit, "append_in", broken)
        with pytest.raises(RuntimeError):
            await deliver(client, body)
    assert await rows(runtime, "deliveries") == []

    again = await deliver(client, body)

    assert again.json()["data"]["duplicate"] is True
    [job] = await rows(runtime, "jobs")
    [row] = await rows(runtime, "deliveries")
    assert row["job_id"] == job["job_id"]


@pytest.mark.parametrize(
    ("name", "event"),
    [("push_default", "push"), ("issues_opened", "issues"), ("issues_opened", "ping")],
)
async def test_push_and_other_events_ignored(runtime, client, name, event):
    response = await deliver(client, fixture_body(name), event=event)

    assert response.status_code == 204
    assert await rows(runtime, "jobs") == []
    [row] = await rows(runtime, "deliveries")
    assert (row["event"], row["outcome"], row["repo"]) == ("other", "ignored", "local/demo-repo")


@pytest.mark.parametrize("action", ["closed", "labeled", "edited"])
async def test_other_pull_request_actions_ignored(runtime, client, action):
    response = await deliver(client, edited("pr_opened", "action", action))

    assert response.status_code == 204
    assert await rows(runtime, "jobs") == []


@pytest.mark.parametrize("repository", [None, 7, {"full_name": 7}, {"full_name": "a/\ud800"}])
async def test_ignored_event_with_unusable_repository(runtime, client, repository):
    body = json.dumps({"repository": repository}).encode()

    response = await deliver(client, body, event="ping")

    assert response.status_code == 204
    [row] = await rows(runtime, "deliveries")
    assert row["repo"] == ""


async def test_ignored_repeat_never_overwrites_enqueued_row(runtime, client):
    await deliver(client, fixture_body("pr_opened"))
    await deliver(client, fixture_body("push_default"), event="push")

    [row] = await rows(runtime, "deliveries")
    assert (row["outcome"], row["event"]) == ("enqueued", "pull_request")


async def test_payload_stored_truncated_to_1mb(runtime, client):
    text = "é".encode() * MAX_STORED_PAYLOAD_BYTES
    body = edited("pr_opened", "pull_request.body", "MARK").replace(b"MARK", text)

    response = await deliver(client, body)

    assert response.status_code == 202
    [row] = await rows(runtime, "deliveries")
    stored = row["payload_json"].encode()
    assert MAX_STORED_PAYLOAD_BYTES - 4 < len(stored) <= MAX_STORED_PAYLOAD_BYTES
    assert body.startswith(stored[:1000])
