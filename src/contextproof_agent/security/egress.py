"""The only HTTP client of the process (COMPONENT_DESIGN C12; THREAT_MODEL T09).

The allowlist is enforced in the transport, so it covers every client built here, including the
one handed to the model SDK, and every redirect hop.

ponytail: hostname allowlist only; add IP pinning if DNS rebinding comes into scope.
"""

import logging
from typing import TYPE_CHECKING, Any, NoReturn

import httpx

from contextproof_agent.domain.errors import EgressBlocked
from contextproof_agent.security.redact import redact

if TYPE_CHECKING:
    from contextproof_agent.audit.log import AuditLog

DEFAULT_ALLOWED_HOSTS = frozenset({"api.github.com", "api.anthropic.com"})
DEFAULT_TIMEOUT_S = 20.0
# Plain HTTP is allowed to this literal address only, for local self-calls.
LOOPBACK_HOST = "127.0.0.1"
# Request extensions that change what goes on the wire without changing the checked URL.
OVERRIDING_EXTENSIONS = frozenset({"target", "sni_hostname"})

logger = logging.getLogger(__name__)


class _AllowlistTransport(httpx.AsyncBaseTransport):
    def __init__(
        self,
        allowed_hosts: frozenset[str],
        inner: httpx.AsyncBaseTransport,
        audit: "AuditLog | None",
    ) -> None:
        self._allowed_hosts = allowed_hosts
        self._inner = inner
        self._audit = audit

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if not self._permits(request):
            await self._block(request)
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()

    def _permits(self, request: httpx.Request) -> bool:
        if OVERRIDING_EXTENSIONS.intersection(request.extensions):
            return False
        url = request.url
        netloc = url.netloc.decode("ascii")
        # A different Host header would reach another virtual host behind an allowed address.
        if request.headers.get("host", netloc) != netloc:
            return False
        host = url.raw_host.decode("ascii")
        if url.scheme == "http":
            return host == LOOPBACK_HOST
        return url.scheme == "https" and host in self._allowed_hosts

    async def _block(self, request: httpx.Request) -> NoReturn:
        # Query, userinfo, headers and body may carry secrets and are never recorded. The path
        # goes to the audit event only, never to the log or the error. DATA section 4 requires
        # redaction here as well as in the audit writer.
        loaded_secrets = () if self._audit is None else self._audit.secrets
        host = redact(request.url.raw_host.decode("ascii"), loaded_secrets)
        logger.warning("egress blocked: %r host=%r", request.method, host)
        if self._audit is not None:
            path = redact(request.url.path, loaded_secrets)
            details = {"host": host, "method": request.method, "path": path}
            await self._audit.append("gateway", "egress.blocked", details)
        raise EgressBlocked(
            f"egress blocked: {request.method} {host}", host=host, method=request.method
        )


class _NoRedirectClient(httpx.AsyncClient):
    """Redirects stay off even when asked for: they would resend credentials and the body."""

    async def send(self, request: httpx.Request, **kw: Any) -> httpx.Response:
        return await super().send(request, **{**kw, "follow_redirects": False})


class EgressClient:
    """HTTPS to allowlisted hostnames only; redirects are never followed."""

    def __init__(
        self,
        allowed_hosts: frozenset[str],
        timeout_s: float = DEFAULT_TIMEOUT_S,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        audit: "AuditLog | None" = None,
    ) -> None:
        hosts = frozenset(host.lower() for host in allowed_hosts)
        if transport is None:
            transport = httpx.AsyncHTTPTransport(trust_env=False)
        self._transport = _AllowlistTransport(hosts, transport, audit)
        self._timeout_s = timeout_s
        self._client = self.sdk_http_client()
        logger.info("egress allowlist: %s", ", ".join(sorted(hosts)))

    async def request(self, method: str, url: str, **kw: Any) -> httpx.Response:
        """Send one request. Raises `EgressBlocked` before any connection is made."""
        return await self._client.request(method, url, **kw)

    def sdk_http_client(self) -> httpx.AsyncClient:
        """A client on the same allowlist transport, for the model SDK (REG MOD-07)."""
        # An explicit transport also means httpx ignores proxy environment variables.
        return _NoRedirectClient(transport=self._transport, timeout=self._timeout_s)

    async def aclose(self) -> None:
        await self._client.aclose()
