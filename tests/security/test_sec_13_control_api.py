"""SEC-13: control API abuse (THREAT_MODEL T13) and dashboard Host check (REG SECF-11)."""

import asyncio

import httpx
import pytest

from contextproof_agent.config import load_settings
from contextproof_agent.runtime.wiring import build_runtime
from contextproof_agent.server.app import create_app
from tests.helpers.builders import SECRET, make_snapshot, webhook_body
from tests.helpers.fake_forge import FakeForge
from tests.helpers.ingress import deliver
from tests.helpers.scripted_provider import ScriptedProvider

TOKEN = "sec13-admin-token-0123456789abcdef"
LOCAL = "http://127.0.0.1:8787"
EVIL_HOST = "evil.example:8787"
DEADLINE_S = 2
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BODY = {"reason": "stop"}
CONTROL_POSTS = ("/api/control/kill", "/api/control/resume")
GUARDED_GETS = (
    "/",
    "/app.js",
    "/app.css",
    "/api/runs",
    "/api/runs/run_unknown",
    "/api/runs/run_unknown/events",
    "/api/stream",
    "/api/control",
)


def make_runtime(tmp_path, **env):
    base = {"GITHUB_WEBHOOK_SECRET": SECRET, "CPA_DB_PATH": str(tmp_path / "sec13.db")}
    settings = load_settings(base | env)
    return build_runtime(settings, forge=FakeForge(make_snapshot()), provider=ScriptedProvider())


def client_for(runtime) -> httpx.AsyncClient:
    app = create_app(runtime.settings, runtime)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=LOCAL)


@pytest.fixture
def runtime(tmp_path):
    built = make_runtime(tmp_path, CPA_ADMIN_TOKEN=TOKEN)
    yield built
    built.close()


@pytest.fixture
async def client(runtime):
    async with client_for(runtime) as opened:
        yield opened


async def assert_untouched(runtime) -> None:
    state = await runtime.control.get()
    assert (state.kill_switch, state.generation) == ("released", 0)
    assert not [e for e in runtime.audit.events if e.type.startswith("control.")]


def assert_unauthorized(response: httpx.Response) -> None:
    assert response.status_code == 401, response.text
    assert response.json()["data"] is None
    assert response.json()["error"]["code"] == "UNAUTHORIZED"


@pytest.mark.parametrize("path", CONTROL_POSTS)
@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        f"Bearer {TOKEN}x",
        f"Bearer {TOKEN[:-1]}",
        f"Basic {TOKEN}",
        TOKEN,
        b"Bearer \xc3\xa9",
    ],
)
async def test_sec_13_kill_requires_token(runtime, client, path, header):
    headers = {} if header is None else {"Authorization": header}

    assert_unauthorized(await client.post(path, json=BODY, headers=headers))
    await assert_untouched(runtime)


@pytest.mark.parametrize("configured", [None, "short-token"])
async def test_sec_13_control_disabled_without_strong_token(tmp_path, configured):
    env = {"CPA_ADMIN_TOKEN": configured} if configured else {}
    built = make_runtime(tmp_path, **env)
    try:
        async with client_for(built) as client:
            for path in CONTROL_POSTS:
                headers = {"Authorization": f"Bearer {configured}"}
                assert_unauthorized(await client.post(path, json=BODY, headers=headers))
        await assert_untouched(built)
    finally:
        built.close()


async def test_sec_13_short_token_refused_even_if_settings_carry_it(tmp_path):
    """`load_settings` drops a short token; the route checks the length itself too."""
    built = make_runtime(tmp_path)
    try:
        weak = built.settings.model_copy(update={"admin_token": _secret("short-token")})
        app = create_app(weak, built)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=LOCAL) as client:
            headers = {"Authorization": "Bearer short-token"}
            assert_unauthorized(await client.post(CONTROL_POSTS[0], json=BODY, headers=headers))
        await assert_untouched(built)
    finally:
        built.close()


def _secret(value: str):
    from pydantic import SecretStr

    return SecretStr(value)


@pytest.mark.parametrize("body", [b"not json", b'{"reason": ""}', b"{}"])
async def test_sec_13_unauthenticated_body_never_judged(runtime, client, body):
    """Authentication comes first: a stranger learns nothing about the body rules."""
    assert_unauthorized(await client.post(CONTROL_POSTS[0], content=body))
    await assert_untouched(runtime)


@pytest.mark.parametrize("path", GUARDED_GETS)
async def test_bad_host_rejected(runtime, client, path):
    response = await client.get(path, headers={"Host": EVIL_HOST})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "HOST_NOT_ALLOWED"
    await assert_untouched(runtime)


@pytest.mark.parametrize("path", CONTROL_POSTS)
@pytest.mark.parametrize(
    "host",
    [
        EVIL_HOST,
        "127.0.0.1",
        "127.0.0.1:80",
        "localhost:8788",
        "127.0.0.1:8787.evil.example",
        "evil.example",
        "[::1]:8787",
        "",
    ],
)
async def test_bad_host_changes_no_state(runtime, client, path, host):
    response = await client.post(path, json=BODY, headers=AUTH | {"Host": host})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "HOST_NOT_ALLOWED"
    await assert_untouched(runtime)


async def test_bad_host_wins_over_bad_query(client):
    response = await client.get("/api/runs?limit=abc", headers={"Host": EVIL_HOST})

    assert response.status_code == 403


def peer_client(runtime, peer: tuple[str, int] | None) -> httpx.AsyncClient:
    """A client at `peer` that claims a loopback Host header."""
    app = create_app(runtime.settings, runtime)
    transport = httpx.ASGITransport(app=app, client=peer)
    return httpx.AsyncClient(transport=transport, base_url=LOCAL)


REMOTE_PEERS = [("192.0.2.7", 50000), ("10.0.0.5", 50000), ("2001:db8::1", 50000)]


@pytest.mark.parametrize("path", GUARDED_GETS + CONTROL_POSTS)
@pytest.mark.parametrize("peer", [*REMOTE_PEERS, None])
async def test_sec_13_remote_peer_refused_despite_local_host(runtime, path, peer):
    """A non-loopback bind: a remote client can send any Host header it likes."""
    method = "POST" if path in CONTROL_POSTS else "GET"
    async with peer_client(runtime, peer) as client, asyncio.timeout(DEADLINE_S):
        # Without the check the event stream is served, and never ends.
        response = await client.request(method, path, json=BODY, headers=AUTH)

    assert response.status_code == 403
    assert response.json()["data"] is None
    assert response.json()["error"]["code"] == "HOST_NOT_ALLOWED"
    await assert_untouched(runtime)


async def test_sec_13_remote_peer_reads_no_run_data(runtime, client):
    run_id = (await deliver(client, webhook_body())).json()["data"]["job_id"]
    paths = ("/api/runs", f"/api/runs/{run_id}", f"/api/runs/{run_id}/events")

    async with peer_client(runtime, REMOTE_PEERS[0]) as remote:
        responses = [await remote.get(path) for path in paths]

    assert [response.status_code for response in responses] == [403, 403, 403]
    assert not [response for response in responses if run_id in response.text]
    assert (await client.get(paths[1])).status_code == 200


async def test_sec_13_remote_peer_still_reaches_webhook_and_healthz(runtime):
    """Both are outside the rule: the webhook is authenticated by its signature."""
    async with peer_client(runtime, REMOTE_PEERS[0]) as remote:
        assert (await deliver(remote, webhook_body())).status_code == 202
        assert (await remote.get("/healthz")).status_code == 200


@pytest.mark.parametrize("host", ["127.0.0.1:8787", "localhost:8787"])
async def test_both_loopback_names_accepted(client, host):
    assert (await client.get("/api/control", headers={"Host": host})).status_code == 200


async def test_host_check_uses_configured_port(tmp_path):
    built = make_runtime(tmp_path, CPA_PORT="9100")
    try:
        async with client_for(built) as client:
            ok = await client.get("/api/control", headers={"Host": "localhost:9100"})
            old = await client.get("/api/control", headers={"Host": "localhost:8787"})
        assert (ok.status_code, old.status_code) == (200, 403)
    finally:
        built.close()


async def test_webhook_and_healthz_not_host_checked(client):
    client.headers["Host"] = EVIL_HOST

    assert (await deliver(client, webhook_body())).status_code == 202
    assert (await client.get("/healthz")).status_code == 200


async def test_sec_13_no_cors_headers(client):
    origin = {"Origin": "https://evil.example"}
    preflight = await client.options(
        CONTROL_POSTS[0], headers=origin | {"Access-Control-Request-Method": "POST"}
    )
    read = await client.get("/api/control", headers=origin)

    for response in (preflight, read):
        assert not [name for name in response.headers if name.startswith("access-control-")]


async def test_sec_13_token_never_leaves_the_server(runtime, client):
    await client.post(CONTROL_POSTS[0], json=BODY, headers=AUTH)
    bodies = [(await client.get(path)).text for path in ("/", "/app.js", "/api/control")]

    assert not [text for text in bodies if TOKEN in text]
    assert not [e for e in runtime.audit.events if TOKEN in str(e.payload)]
