"""Webhook ingress test helpers: fixtures on disk, signed delivery and table reads."""

import json
from pathlib import Path

import httpx

from contextproof_agent.runtime.wiring import Runtime
from tests.helpers.builders import signed_headers

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "webhooks"


def fixture_body(name: str) -> bytes:
    return (FIXTURES / f"{name}.json").read_bytes()


def edited(name: str, path: str, value: object) -> bytes:
    """Fixture with one dotted-path field replaced."""
    payload = json.loads(fixture_body(name))
    *parents, leaf = path.split(".")
    node = payload
    for key in parents:
        node = node[key]
    node[leaf] = value
    return json.dumps(payload).encode()


async def deliver(
    client: httpx.AsyncClient, body: bytes, event: str = "pull_request", delivery: str = "d-1"
) -> httpx.Response:
    headers = signed_headers(body) | {"X-GitHub-Event": event, "X-GitHub-Delivery": delivery}
    return await client.post("/webhooks/github", content=body, headers=headers)


async def rows(runtime: Runtime, table: str) -> list[dict]:
    query = f"SELECT * FROM {table}"
    found = await runtime.db.read(lambda conn: conn.execute(query).fetchall())
    return [dict(row) for row in found]


async def table_counts(runtime: Runtime) -> dict[str, int]:
    query = "SELECT name FROM sqlite_master WHERE type = 'table'"
    names = await runtime.db.read(lambda conn: conn.execute(query).fetchall())
    return {row["name"]: len(await rows(runtime, row["name"])) for row in names}


def audit_outcomes(runtime: Runtime) -> list[str]:
    return [e.payload["outcome"] for e in runtime.audit.events if e.type == "delivery.received"]
