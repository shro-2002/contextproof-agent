"""EgressClient: allowlist, HTTPS, no redirects, SDK traffic (WP-13; REG MOD-07)."""

import ast
import logging
import socket
from pathlib import Path

import anthropic
import httpx
import pytest

from contextproof_agent.domain.errors import EgressBlocked
from contextproof_agent.security.egress import DEFAULT_ALLOWED_HOSTS, EgressClient

SRC = Path(__file__).resolve().parents[3] / "src" / "contextproof_agent"


class Recorder:
    """MockTransport handler that records every request reaching the network layer."""

    def __init__(self, response: httpx.Response | None = None) -> None:
        self.sent: list[httpx.Request] = []
        self._response = response

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        return self._response or httpx.Response(200, json={"ok": True})


def make_client(
    recorder: Recorder,
    hosts: frozenset[str] = DEFAULT_ALLOWED_HOSTS,
    loopback_port: int | None = None,
) -> EgressClient:
    transport = httpx.MockTransport(recorder)
    return EgressClient(hosts, transport=transport, loopback_port=loopback_port)


def test_default_allowlist_is_github_and_anthropic():
    assert DEFAULT_ALLOWED_HOSTS == {"api.github.com", "api.anthropic.com"}


async def test_allowlisted_host_sent():
    recorder = Recorder()
    response = await make_client(recorder).request(
        "GET", "https://api.github.com/repos/a/b", params={"page": "2"}
    )
    assert response.status_code == 200
    assert [str(r.url) for r in recorder.sent] == ["https://api.github.com/repos/a/b?page=2"]


async def test_extra_hosts_match_case_insensitively():
    recorder = Recorder()
    client = make_client(recorder, frozenset({"GHE.Example.Test"}))
    await client.request("GET", "https://ghe.example.test/api")
    assert len(recorder.sent) == 1


async def test_hosts_not_listed_are_blocked_even_when_default():
    recorder = Recorder()
    with pytest.raises(EgressBlocked):
        await make_client(recorder, frozenset()).request("GET", "https://api.github.com/")
    assert recorder.sent == []


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example.invalid/",
        "https://sub.api.github.com/",
        "https://api.github.com./",
        "https://xapi.github.com/",
        "https://api.github.com@evil.example.invalid/",
        "https://api.github.com:443@evil.example.invalid/",
        "https://evil.example.invalid/https://api.github.com/",
        "https://evil.example.invalid#@api.github.com",
        "https://api.g\u0456thub.com/",
        "https://[::1]/",
        "https://140.82.112.5/",
        "https://127.0.0.1/",
        "ftp://api.github.com/",
        "file:///etc/passwd",
        "//api.github.com/",
    ],
)
async def test_adversarial_urls_blocked(url):
    recorder = Recorder()
    with pytest.raises(EgressBlocked):
        await make_client(recorder).request("GET", url)
    assert recorder.sent == []


async def test_localhost_self_call_only_127_0_0_1():
    recorder = Recorder()
    client = make_client(recorder, loopback_port=8787)
    await client.request("POST", "http://127.0.0.1:8787/webhook")
    assert len(recorder.sent) == 1
    for url in (
        "http://localhost:8787/",
        "http://[::1]:8787/",
        "http://127.0.0.2/",
        "http://0.0.0.0/",
        "http://127.0.0.1.evil.example.invalid/",
        "http://localhost.evil.example.invalid/",
    ):
        with pytest.raises(EgressBlocked):
            await client.request("GET", url)
    assert len(recorder.sent) == 1


async def test_spoofed_host_header_blocked():
    """Domain fronting: allowlisted URL, different virtual host."""
    recorder = Recorder()
    with pytest.raises(EgressBlocked):
        await make_client(recorder).request(
            "GET", "https://api.github.com/", headers={"Host": "evil.example.invalid"}
        )
    assert recorder.sent == []


@pytest.mark.parametrize("follow", [False, True])
async def test_redirect_not_followed(follow):
    target = "https://evil.example.invalid/steal"
    recorder = Recorder(httpx.Response(302, headers={"location": target}))
    response = await make_client(recorder).request(
        "GET", "https://api.github.com/x", follow_redirects=follow
    )
    assert response.status_code == 302
    assert len(recorder.sent) == 1


@pytest.mark.parametrize("location", ["https://evil.example.invalid/", "http://127.0.0.1:9999/"])
async def test_sdk_client_cannot_be_told_to_follow_redirects(location):
    """A forced redirect would resend the API key header and body to the new location."""
    recorder = Recorder(httpx.Response(307, headers={"location": location}))
    sdk = make_client(recorder).sdk_http_client()
    response = await sdk.post("https://api.anthropic.com/v1", content=b"x", follow_redirects=True)
    async with sdk.stream("GET", "https://api.anthropic.com/v1", follow_redirects=True) as streamed:
        assert streamed.status_code == 307
    assert response.status_code == 307
    assert [r.url.host for r in recorder.sent] == ["api.anthropic.com"] * 2


@pytest.mark.parametrize(
    "extensions",
    [{"target": b"http://evil.example.invalid/x"}, {"sni_hostname": "evil.example.invalid"}],
)
async def test_wire_overriding_extensions_blocked(extensions):
    """These change the request line or TLS server name without changing the checked URL."""
    recorder = Recorder()
    with pytest.raises(EgressBlocked):
        await make_client(recorder).request("GET", "https://api.github.com/", extensions=extensions)
    assert recorder.sent == []


def test_sdk_http_client_does_not_follow_redirects_by_default():
    sdk = make_client(Recorder()).sdk_http_client()
    assert isinstance(sdk, httpx.AsyncClient)
    assert sdk.follow_redirects is False


async def test_sdk_http_client_enforces_allowlist():
    recorder = Recorder()
    sdk = make_client(recorder).sdk_http_client()
    with pytest.raises(EgressBlocked):
        await sdk.post("https://evil.example.invalid/v1/messages", json={"a": 1})
    assert recorder.sent == []
    assert (await sdk.get("https://api.anthropic.com/v1/models")).status_code == 200


async def call_model(egress: EgressClient, base_url: str) -> None:
    sdk = anthropic.AsyncAnthropic(
        api_key="not-a-real-key",
        base_url=base_url,
        max_retries=0,
        http_client=egress.sdk_http_client(),
    )
    await sdk.messages.create(
        model="claude-haiku-5-5", max_tokens=1, messages=[{"role": "user", "content": "x"}]
    )


async def test_sdk_client_uses_egress_transport():
    """Real SDK object. It wraps transport errors, so the cause carries EgressBlocked."""
    recorder = Recorder()
    with pytest.raises(anthropic.APIConnectionError) as caught:
        await call_model(make_client(recorder), "https://evil.example.invalid")
    assert isinstance(caught.value.__cause__, EgressBlocked)
    assert recorder.sent == []


async def test_sdk_allowed_call_passes_through_egress_transport():
    recorder = Recorder(httpx.Response(401, json={"type": "error", "error": {"type": "x"}}))
    with pytest.raises(anthropic.AuthenticationError):
        await call_model(make_client(recorder), "https://api.anthropic.com")
    assert [r.url.host for r in recorder.sent] == ["api.anthropic.com"]


async def test_proxy_environment_ignored(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://proxy.example.invalid:3128")
    recorder = Recorder()
    egress = make_client(recorder)
    await egress.request("GET", "https://api.github.com/")
    sdk = egress.sdk_http_client()
    await sdk.get("https://api.anthropic.com/")
    with pytest.raises(EgressBlocked):
        await sdk.get("https://proxy.example.invalid/")
    assert len(recorder.sent) == 2


def test_certificate_environment_ignored(monkeypatch, tmp_path):
    """The real transport must not take its trust store from the environment."""
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "missing-ca.pem"))
    assert EgressClient(DEFAULT_ALLOWED_HOSTS)


@pytest.fixture
def network_attempts(monkeypatch) -> list[str]:
    """Record and refuse name resolution and socket connects."""
    attempts: list[str] = []

    def refuse(*args: object, **kwargs: object) -> None:
        attempts.append(repr(args[:2]))
        raise OSError("network disabled in tests")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    return attempts


async def test_real_transport_opens_no_socket_when_blocked(network_attempts):
    egress = EgressClient(DEFAULT_ALLOWED_HOSTS)
    with pytest.raises(EgressBlocked):
        await egress.request("GET", "https://evil.example.invalid/")
    with pytest.raises(EgressBlocked):
        await egress.sdk_http_client().get("http://api.anthropic.com/")
    assert network_attempts == []
    await egress.aclose()


async def test_network_probe_detects_a_real_attempt(network_attempts):
    """Control for the test above: an allowed host does reach the patched network layer."""
    egress = EgressClient(frozenset({"allowed.example.invalid"}))
    with pytest.raises(httpx.ConnectError):
        await egress.request("GET", "https://allowed.example.invalid/")
    assert network_attempts
    await egress.aclose()


async def test_aclose_closes_the_client():
    egress = make_client(Recorder())
    await egress.aclose()
    with pytest.raises(RuntimeError):
        await egress.request("GET", "https://api.github.com/")


def test_allowlist_logged_at_startup(caplog):
    with caplog.at_level(logging.INFO, logger="contextproof_agent.security.egress"):
        EgressClient(DEFAULT_ALLOWED_HOSTS)
    assert "egress allowlist: api.anthropic.com, api.github.com" in caplog.text


def imports_httpx(path: Path) -> bool:
    for node in ast.walk(ast.parse(path.read_text())):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names = [node.module or ""]
        if any(name.split(".")[0] in {"httpx", "httpx2"} for name in names):
            return True
    return False


def test_httpx_imported_only_in_egress():
    importers = [p.relative_to(SRC).as_posix() for p in SRC.rglob("*.py") if imports_httpx(p)]
    assert importers == ["security/egress.py"]
