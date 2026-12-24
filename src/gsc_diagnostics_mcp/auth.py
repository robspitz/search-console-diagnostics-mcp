"""One-time local helper to mint a read-only refresh token.

Run ``search-console-diagnostics-mcp auth`` on your own machine. It opens
Google's consent screen in your browser, catches the redirect on a loopback
address, exchanges the code, and prints the refresh token to your terminal
once. The token is never written to a file by this code; you paste it into
your host's secret store yourself.

The consent request asks for exactly one scope,
``https://www.googleapis.com/auth/webmasters.readonly``, with offline access
so Google issues a refresh token. Nothing here can grant write access.
"""

from __future__ import annotations

import getpass
import json
import secrets
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from .client import TOKEN_URL
from .config import READONLY_SCOPE

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
REDIRECT_HOST = "127.0.0.1"
REDIRECT_PORT = 8765
REDIRECT_URI = f"http://{REDIRECT_HOST}:{REDIRECT_PORT}/"


def build_auth_url(client_id: str, state: str) -> str:
    """Google consent URL: read-only scope only, offline access, loopback."""
    params = {
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": READONLY_SCOPE,
        "access_type": "offline",
        # Force a fresh consent so Google issues a refresh token even if this
        # client was authorised before.
        "prompt": "consent",
        "state": state,
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(params)


def exchange_code(client_id: str, client_secret: str, code: str) -> dict[str, Any]:
    body = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": REDIRECT_URI,
        }
    ).encode()
    request = urllib.request.Request(
        TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def run_auth() -> int:
    print("Google Cloud OAuth client (Desktop app type). See README setup.")
    client_id = input("Client ID: ").strip()
    client_secret = getpass.getpass("Client secret (not echoed): ").strip()
    if not client_id or not client_secret:
        print("Both values are required.")
        return 1

    state = secrets.token_urlsafe(24)
    result: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - stdlib naming
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if query.get("state", [""])[0] != state:
                result["error"] = "State mismatch; ignoring this redirect."
            elif "code" in query:
                result["code"] = query["code"][0]
            else:
                result["error"] = query.get("error", ["No code returned."])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"<p>Done. You can close this tab and return to the terminal.</p>"
            )

        def log_message(self, *args: object) -> None:
            pass  # keep codes out of any log

    url = build_auth_url(client_id, state)
    print("\nOpening Google's consent screen. It should ask for read-only")
    print("Search Console access and nothing else. If the browser does not")
    print(f"open, visit:\n{url}\n")
    webbrowser.open(url)
    with HTTPServer((REDIRECT_HOST, REDIRECT_PORT), Handler) as server:
        server.handle_request()

    if "code" not in result:
        print(f"Authorisation failed: {result.get('error', 'unknown error')}")
        return 1
    payload = exchange_code(client_id, client_secret, result["code"])
    refresh_token = payload.get("refresh_token")
    if not refresh_token:
        print(
            "Google did not return a refresh token. Remove this app's access "
            "at myaccount.google.com/permissions and run auth again."
        )
        return 1
    print("\nYour refresh token (shown once, not saved anywhere):\n")
    print(refresh_token)
    print(
        "\nStore it with GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in your "
        "host's secret store. Never commit it."
    )
    return 0
