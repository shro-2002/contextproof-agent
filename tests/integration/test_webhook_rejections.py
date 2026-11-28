"""WP-15 refused requests: allowlist, size, shape, signature and the rejection log."""

import logging
from collections.abc import AsyncIterator

import pytest

from contextproof_agent.server.webhook import MAX_BODY_BYTES, RejectionLog
from tests.helpers.builders import signed_headers
from tests.helpers.ingress import (
    audit_outcomes,
    deliver,
    edited,
    fixture_body,
    rows,
    table_counts,
)

WEBHOOK_LOGGER = "contextproof_agent.server.webhook"


async def test_not_allowlisted_403(runtime, client):
    body = fixture_body("pr_opened").replace(b"local/demo-repo", b"someone/else")

    response = await deliver(client, body)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "REPO_NOT_ALLOWED"
    assert await rows(runtime, "jobs") == []
    [row] = await rows(runtime, "deliveries")
    assert (row["repo"], row["outcome"]) == ("someone/else", "rejected")
    assert (row["payload_json"], row["job_id"]) == ("{}", None)
    assert audit_outcomes(runtime) == ["rejected"]


async def test_rejected_delivery_can_be_redelivered_once_allowed(runtime, client):
    """A delivery that never produced a job is not a duplicate (operator fixes the allowlist)."""
    refused = fixture_body("pr_opened").replace(b"local/demo-repo", b"someone/else")
    await deliver(client, refused)

    response = await deliver(client, fixture_body("pr_opened"))

    assert response.json()["data"]["duplicate"] is False
    [row] = await rows(runtime, "deliveries")
    assert (row["outcome"], row["repo"]) == ("enqueued", "local/demo-repo")
    assert row["job_id"] == response.json()["data"]["job_id"]


async def test_oversize_413(runtime, client):
    before = await table_counts(runtime)
    body = b" " * (MAX_BODY_BYTES + 1)

    response = await deliver(client, body)

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert await table_counts(runtime) == before


async def test_oversize_stream_stops_reading_early(client):
    chunk, sent = b" " * (1024 * 1024), []

    async def endless() -> AsyncIterator[bytes]:
        for index in range(50):
            sent.append(index)
            yield chunk

    response = await client.post("/webhooks/github", content=endless())

    assert response.status_code == 413
    assert len(sent) == MAX_BODY_BYTES // len(chunk) + 1


async def test_body_exactly_at_cap_accepted(client):
    body = fixture_body("pr_opened")

    response = await deliver(client, body + b" " * (MAX_BODY_BYTES - len(body)))

    assert response.status_code == 202


MALFORMED = {
    "not-json": b"{not json",
    "empty": b"",
    "array": b"[]",
    "scalar": b"7",
    "missing-keys": b'{"action":"opened"}',
    "not-utf8": b'{"a":"\xff"}',
    "utf16": '{"a":1}'.encode("utf-16"),
    "deep-nesting": b"[" * 100_000,
    "huge-integer": b'{"a":' + b"9" * 5000 + b"}",
    "number-as-string": edited("pr_opened", "number", "7"),
    "number-bool": edited("pr_opened", "number", True),
    "number-zero": edited("pr_opened", "number", 0),
    "number-overflow": edited("pr_opened", "number", 10**30),
    "bad-sha": edited("pr_opened", "pull_request.head.sha", "HEAD"),
    "option-ref": edited("pr_opened", "pull_request.head.ref", "--upload-pack=x"),
    "surrogate-ref": edited("pr_opened", "pull_request.head.ref", "a\ud800"),
    "surrogate-fork": edited("pr_opened", "pull_request.head.repo.full_name", "a/\ud800"),
    "surrogate-base": edited("pr_opened", "pull_request.base.ref", "\udfff"),
    "null-head-repo": edited("pr_opened", "pull_request.head.repo", None),
    "bad-repo-name": edited("pr_opened", "repository.full_name", "a/b/c"),
    "repo-not-string": edited("pr_opened", "repository.full_name", 7),
    "action-list": edited("pr_opened", "action", ["opened"]),
}


@pytest.mark.parametrize("body", list(MALFORMED.values()), ids=list(MALFORMED))
async def test_malformed_payload_400(runtime, client, body):
    before = await table_counts(runtime)

    response = await deliver(client, body)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "MALFORMED_PAYLOAD"
    assert await table_counts(runtime) == before
    assert runtime.audit.events == []


@pytest.mark.parametrize("delivery", ["", "a b", "x" * 101, "d;DROP", "é"])
async def test_malformed_delivery_header_400(runtime, client, delivery):
    body = fixture_body("pr_opened")
    headers = signed_headers(body) | {"X-GitHub-Delivery": delivery.encode("latin-1")}

    response = await client.post("/webhooks/github", content=body, headers=headers)

    assert response.status_code == 400
    assert await rows(runtime, "jobs") == await rows(runtime, "deliveries") == []


async def test_unsigned_request_writes_nothing(runtime, client, monkeypatch):
    before = await table_counts(runtime)

    async def forbidden(op):
        raise AssertionError("database touched before a valid signature")

    body = fixture_body("pr_opened")
    with monkeypatch.context() as patch:
        patch.setattr(runtime.db, "write", forbidden)
        patch.setattr(runtime.db, "read", forbidden)
        missing = await client.post("/webhooks/github", content=body)
        headers = signed_headers(body, secret="wrong" * 8)
        wrong = await client.post("/webhooks/github", content=body, headers=headers)

    assert (missing.status_code, wrong.status_code) == (401, 401)
    assert await table_counts(runtime) == before
    assert runtime.audit.events == []


async def test_rejection_log_rate_limited(app, client, caplog):
    now = [100.0]
    app.state.rejections = RejectionLog(clock=lambda: now[0])
    caplog.set_level(logging.WARNING, logger=WEBHOOK_LOGGER)

    for _ in range(100):
        await client.post("/webhooks/github", content=b"{}")
    assert len(caplog.records) == 1
    now[0] += 9.9
    await client.post("/webhooks/github", content=b"{}")
    assert len(caplog.records) == 1
    now[0] += 0.2
    await client.post("/webhooks/github", content=b"{}")

    assert len(caplog.records) == 2
    assert "101 rejected" in caplog.records[1].getMessage()


async def test_rejection_log_is_shared_by_400_401_413(client, caplog):
    caplog.set_level(logging.WARNING, logger=WEBHOOK_LOGGER)

    await client.post("/webhooks/github", content=b"{}")
    await deliver(client, b"{not json")
    await deliver(client, b" " * (MAX_BODY_BYTES + 1))

    assert len(caplog.records) == 1


async def test_accepted_requests_are_not_logged_as_rejections(client, caplog):
    caplog.set_level(logging.WARNING, logger=WEBHOOK_LOGGER)

    await deliver(client, fixture_body("pr_opened"))
    await deliver(client, fixture_body("push_default"), event="push", delivery="d-2")

    assert caplog.records == []


async def test_client_disconnect_mid_body_400_writes_nothing(runtime, app):
    before = await table_counts(runtime)
    messages = iter(
        [{"type": "http.request", "body": b"{", "more_body": True}, {"type": "http.disconnect"}]
    )
    sent: list[dict] = []

    async def receive() -> dict:
        return next(messages)

    async def send(message: dict) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/webhooks/github",
        "query_string": b"",
        "headers": [],
    }
    await app(scope, receive, send)

    assert sent[0]["status"] == 400
    assert await table_counts(runtime) == before
