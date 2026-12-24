"""Internet-facing Streamable HTTP transport, protected by a single API key.

Env:
  MCP_API_KEY   required, at least 32 characters; clients send
                ``Authorization: Bearer <key>`` (or ``X-API-Key: <key>``)
  PORT          listen port (default 8080)

Same transport pattern as the companion icloud-readonly-mcp project: failed
auth is rate limited (10 failures per IP per 5 minutes, then HTTP 429),
cross-site browser origins are refused, and GET /healthz is the only open
route, for platform health checks.
"""

from __future__ import annotations

import hmac
import json
import os
import time
from collections import defaultdict, deque
from typing import Any
from urllib.parse import urlsplit

import uvicorn
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .server import server

MCP_PATH = "/mcp"
_LOCAL_ORIGINS = frozenset({"localhost", "127.0.0.1", "::1"})
_SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"cache-control", b"no-store"),
    (b"referrer-policy", b"no-referrer"),
)


def _is_origin_allowed(headers: dict[bytes, bytes]) -> bool:
    raw_origin = headers.get(b"origin")
    if not raw_origin:
        return True
    try:
        origin_host = (urlsplit(raw_origin.decode("latin-1").strip()).hostname or "").lower()
    except ValueError:
        return False
    if not origin_host:
        return False
    if origin_host in _LOCAL_ORIGINS:
        return True
    raw_host = headers.get(b"host", b"").decode("latin-1").strip().lower()
    if raw_host:
        request_host = (urlsplit(f"//{raw_host}").hostname or "").lower()
        if request_host and origin_host == request_host:
            return True
    return False


def _with_security_headers(send: Send) -> Send:
    async def wrapped(message: Message) -> None:
        if message["type"] == "http.response.start":
            existing = list(message.get("headers", []))
            present = {k.lower() for k, _ in existing}
            for k, v in _SECURITY_HEADERS:
                if k not in present:
                    existing.append((k, v))
            message = {**message, "headers": existing}
        await send(message)

    return wrapped


class ApiKeyMiddleware:
    _MAX_FAILURES = 10
    _WINDOW_SECONDS = 300

    def __init__(self, app: ASGIApp, api_key: str) -> None:
        self.app = app
        self.api_key = api_key.encode()
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def _client_ip(self, scope: Scope, headers: dict[bytes, bytes]) -> str:
        forwarded = headers.get(b"x-forwarded-for", b"").decode("latin-1").split(",")[0].strip()
        if forwarded:
            return forwarded
        client = scope.get("client")
        return client[0] if client else "unknown"

    def _rate_limited(self, ip: str, now: float) -> bool:
        q = self._failures[ip]
        while q and now - q[0] > self._WINDOW_SECONDS:
            q.popleft()
        return len(q) >= self._MAX_FAILURES

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["path"] == "/healthz":
            await _respond(send, 200, {"ok": True})
            return
        headers = {k.lower(): v for k, v in scope["headers"]}
        if not _is_origin_allowed(headers):
            await _respond(send, 403, {"error": "Forbidden origin."})
            return
        supplied = b""
        auth = headers.get(b"authorization", b"")
        if auth[:7].lower() == b"bearer ":
            supplied = auth[7:].strip()
        elif b"x-api-key" in headers:
            supplied = headers[b"x-api-key"].strip()
        ip = self._client_ip(scope, headers)
        now = time.monotonic()
        if self._rate_limited(ip, now):
            await _respond(send, 429, {"error": "Too many failed attempts. Try again later."})
            return
        if not supplied or not hmac.compare_digest(supplied, self.api_key):
            self._failures[ip].append(now)
            await _respond(
                send,
                401,
                {"error": "Missing or invalid API key. Send 'Authorization: Bearer <key>'."},
                extra=[(b"www-authenticate", b'Bearer realm="search-console-diagnostics-mcp"')],
            )
            return
        if scope["path"] in ("", "/"):
            scope = dict(scope, path=MCP_PATH, raw_path=MCP_PATH.encode())
        await self.app(scope, receive, _with_security_headers(send))


async def _respond(
    send: Send, status: int, body: dict[str, Any], extra: list[tuple[bytes, bytes]] | None = None
) -> None:
    payload = json.dumps(body).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode())]
            + list(_SECURITY_HEADERS)
            + (extra or []),
        }
    )
    await send({"type": "http.response.body", "body": payload})


def build_app(api_key: str) -> ASGIApp:
    if len(api_key) < 32:
        raise SystemExit("MCP_API_KEY must be at least 32 characters.")
    inner = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        host="0.0.0.0",
    )
    return ApiKeyMiddleware(inner, api_key)


def run() -> None:
    api_key = os.environ.get("MCP_API_KEY", "")
    if not api_key:
        raise SystemExit("Set MCP_API_KEY before starting the HTTP server.")
    uvicorn.run(
        build_app(api_key),
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8080")),
        proxy_headers=True,
    )
