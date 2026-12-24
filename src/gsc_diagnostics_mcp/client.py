"""Minimal read-only Google Search Console API client.

Only three HTTP calls exist in this module:

1. POST to Google's token endpoint to exchange the refresh token for a
   short-lived access token (the refresh token itself was minted with the
   read-only scope - see auth.py).
2. GET the sites list.
3. POST a Search Analytics *query* - a read operation despite the POST verb;
   the API has no GET form for it.

There is no code for submitting sitemaps, requesting indexing, adding or
removing sites, or changing any setting, and the OAuth scope requested is
``webmasters.readonly``, so Google would refuse writes even if a caller
somehow asked for one. Read-only is enforced by Google, not just by us.

The HTTP transport is injectable so tests can run against a fake opener and
assert exactly what would be sent. No test makes a real API call.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from .config import READONLY_SCOPE, Config

TOKEN_URL = "https://oauth2.googleapis.com/token"
API_BASE = "https://searchconsole.googleapis.com/webmasters/v3"

# Dimensions the Search Analytics API supports that make sense for diagnostics.
ALLOWED_DIMENSIONS = frozenset(
    {"query", "page", "country", "device", "date", "searchAppearance"}
)
ALLOWED_SEARCH_TYPES = frozenset({"web", "image", "video", "news", "discover", "googleNews"})
MAX_ROW_LIMIT = 25_000  # the API's own per-request cap

# An opener takes a urllib Request and returns a response with .read().
Opener = Callable[[urllib.request.Request], Any]


class SearchConsoleError(RuntimeError):
    """An API or auth failure, phrased without leaking credentials."""


def _default_opener(request: urllib.request.Request) -> Any:
    return urllib.request.urlopen(request, timeout=30)


class SearchConsoleClient:
    def __init__(self, config: Config, opener: Opener | None = None) -> None:
        self._config = config
        self._opener = opener or _default_opener
        self._access_token: str | None = None
        self._access_token_expires_at = 0.0

    # ------------------------------------------------------------------ auth

    def _token(self) -> str:
        if self._access_token and time.monotonic() < self._access_token_expires_at:
            return self._access_token
        body = urllib.parse.urlencode(
            {
                "client_id": self._config.client_id,
                "client_secret": self._config.client_secret,
                "refresh_token": self._config.refresh_token,
                "grant_type": "refresh_token",
                "scope": READONLY_SCOPE,
            }
        ).encode()
        request = urllib.request.Request(
            TOKEN_URL,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        payload = self._send(request, what="token refresh")
        token = payload.get("access_token")
        if not token:
            raise SearchConsoleError(
                "Google's token endpoint did not return an access token. "
                "Check the refresh token was minted with the read-only scope "
                "and has not been revoked."
            )
        self._access_token = str(token)
        # Refresh a minute early; expires_in is normally 3600.
        expires_in = float(payload.get("expires_in", 3600))
        self._access_token_expires_at = time.monotonic() + max(0.0, expires_in - 60)
        return self._access_token

    # ------------------------------------------------------------------ http

    def _send(self, request: urllib.request.Request, *, what: str) -> dict[str, Any]:
        try:
            with self._opener(request) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            # Deliberately do not echo the response body or request details:
            # error text from auth endpoints can contain credential hints.
            raise SearchConsoleError(
                f"Search Console {what} failed with HTTP {exc.code}. "
                + _hint_for_status(exc.code)
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SearchConsoleError(
                f"Search Console {what} could not reach Google ({type(exc).__name__})."
            ) from None
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            raise SearchConsoleError(
                f"Search Console {what} returned a non-JSON response."
            ) from None
        if not isinstance(payload, dict):
            raise SearchConsoleError(
                f"Search Console {what} returned an unexpected response shape."
            )
        return payload

    def _api(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        request = urllib.request.Request(
            API_BASE + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={
                "Authorization": f"Bearer {self._token()}",
                "Content-Type": "application/json",
            },
            method=method,
        )
        return self._send(request, what="request")

    # ----------------------------------------------------------------- reads

    def list_sites(self) -> list[dict[str, Any]]:
        payload = self._api("GET", "/sites")
        sites = payload.get("siteEntry") or []
        return [
            {
                "site_url": site.get("siteUrl"),
                "permission_level": site.get("permissionLevel"),
            }
            for site in sites
            if isinstance(site, dict)
        ]

    def query_performance(
        self,
        site_url: str,
        start_date: str,
        end_date: str,
        dimensions: list[str] | None = None,
        row_limit: int = 1000,
        search_type: str = "web",
    ) -> list[dict[str, Any]]:
        """One Search Analytics query. Returns rows exactly as Google sends them."""
        dimensions = list(dimensions or [])
        unknown = [d for d in dimensions if d not in ALLOWED_DIMENSIONS]
        if unknown:
            raise SearchConsoleError(
                "Unsupported dimension(s): "
                + ", ".join(sorted(unknown))
                + ". Allowed: "
                + ", ".join(sorted(ALLOWED_DIMENSIONS))
                + "."
            )
        if search_type not in ALLOWED_SEARCH_TYPES:
            raise SearchConsoleError(
                f"Unsupported search type {search_type!r}. Allowed: "
                + ", ".join(sorted(ALLOWED_SEARCH_TYPES))
                + "."
            )
        if not 1 <= row_limit <= MAX_ROW_LIMIT:
            raise SearchConsoleError(
                f"row_limit must be between 1 and {MAX_ROW_LIMIT} (the API cap)."
            )
        quoted_site = urllib.parse.quote(site_url, safe="")
        payload = self._api(
            "POST",
            f"/sites/{quoted_site}/searchAnalytics/query",
            body={
                "startDate": start_date,
                "endDate": end_date,
                "dimensions": dimensions,
                "rowLimit": row_limit,
                "type": search_type,
                "dataState": "final",
            },
        )
        rows = payload.get("rows") or []
        return [row for row in rows if isinstance(row, dict)]


def _hint_for_status(code: int) -> str:
    if code in (400, 401):
        return (
            "This usually means the refresh token is invalid, revoked, or was "
            "not minted with the read-only scope. Re-run the auth helper."
        )
    if code == 403:
        return (
            "This usually means the Search Console API is not enabled in the "
            "Google Cloud project, or the account has no access to that site."
        )
    if code == 404:
        return "Check the site URL exactly matches a property in Search Console."
    if code == 429:
        return "Rate limited by Google; wait and retry."
    return "See the Search Console API documentation for this status."
