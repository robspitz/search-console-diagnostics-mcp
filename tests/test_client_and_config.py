"""Client/config/auth tests against a fake transport. No real API calls."""

import io
import json
import urllib.error
import urllib.parse

import pytest

from gsc_diagnostics_mcp import auth
from gsc_diagnostics_mcp.client import SearchConsoleClient, SearchConsoleError
from gsc_diagnostics_mcp.config import READONLY_SCOPE, CredentialsMissing, Config, load_config

CONFIG = Config(
    client_id="test-client-id",
    client_secret="test-client-secret",
    refresh_token="test-refresh-token",
)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class FakeOpener:
    """Records requests; replies token first, then queued payloads."""

    def __init__(self, *payloads):
        self.requests = []
        self.payloads = list(payloads)

    def __call__(self, request):
        self.requests.append(request)
        if "oauth2.googleapis.com" in request.full_url:
            payload = {"access_token": "fake-access-token", "expires_in": 3600}
        else:
            payload = self.payloads.pop(0)
        return FakeResponse(json.dumps(payload).encode())


def test_token_refresh_requests_readonly_scope_only():
    opener = FakeOpener({"siteEntry": []})
    SearchConsoleClient(CONFIG, opener=opener).list_sites()
    token_request = opener.requests[0]
    body = urllib.parse.parse_qs(token_request.data.decode())
    assert body["scope"] == [READONLY_SCOPE]
    assert body["grant_type"] == ["refresh_token"]


def test_list_sites_shape():
    opener = FakeOpener(
        {"siteEntry": [{"siteUrl": "sc-domain:example.com", "permissionLevel": "siteOwner"}]}
    )
    sites = SearchConsoleClient(CONFIG, opener=opener).list_sites()
    assert sites == [{"site_url": "sc-domain:example.com", "permission_level": "siteOwner"}]
    assert opener.requests[1].method == "GET"


def test_query_performance_body_and_url_quoting():
    opener = FakeOpener({"rows": [{"keys": ["q"], "clicks": 1, "impressions": 10, "ctr": 0.1, "position": 3.0}]})
    rows = SearchConsoleClient(CONFIG, opener=opener).query_performance(
        "sc-domain:example.com", "2026-11-24", "2026-12-21", ["query"], row_limit=100
    )
    assert len(rows) == 1
    request = opener.requests[1]
    assert "sc-domain%3Aexample.com" in request.full_url
    assert request.full_url.endswith("/searchAnalytics/query")
    body = json.loads(request.data.decode())
    assert body == {
        "startDate": "2026-11-24",
        "endDate": "2026-12-21",
        "dimensions": ["query"],
        "rowLimit": 100,
        "type": "web",
        "dataState": "final",
    }


def test_query_performance_rejects_bad_dimension_and_row_limit():
    client = SearchConsoleClient(CONFIG, opener=FakeOpener())
    with pytest.raises(SearchConsoleError):
        client.query_performance("sc-domain:example.com", "2026-01-01", "2026-01-28", ["banana"])
    with pytest.raises(SearchConsoleError):
        client.query_performance("sc-domain:example.com", "2026-01-01", "2026-01-28", ["query"], row_limit=25001)


def test_http_error_does_not_leak_credentials():
    def failing_opener(request):
        raise urllib.error.HTTPError(request.full_url, 401, "nope", hdrs=None, fp=None)

    with pytest.raises(SearchConsoleError) as excinfo:
        SearchConsoleClient(CONFIG, opener=failing_opener).list_sites()
    message = str(excinfo.value)
    assert "test-client-secret" not in message
    assert "test-refresh-token" not in message
    assert "401" in message


def test_access_token_is_cached():
    opener = FakeOpener({"siteEntry": []}, {"siteEntry": []})
    client = SearchConsoleClient(CONFIG, opener=opener)
    client.list_sites()
    client.list_sites()
    token_calls = [r for r in opener.requests if "oauth2" in r.full_url]
    assert len(token_calls) == 1


def test_load_config_missing_names_only():
    with pytest.raises(CredentialsMissing) as excinfo:
        load_config({"GOOGLE_CLIENT_ID": "x"})
    message = str(excinfo.value)
    assert "GOOGLE_CLIENT_SECRET" in message
    assert "GOOGLE_REFRESH_TOKEN" in message


def test_load_config_default_site_optional():
    config = load_config(
        {
            "GOOGLE_CLIENT_ID": "a",
            "GOOGLE_CLIENT_SECRET": "b",
            "GOOGLE_REFRESH_TOKEN": "c",
        }
    )
    assert config.default_site is None


def test_auth_url_requests_readonly_scope_and_offline_access():
    url = auth.build_auth_url("client-123", "state-xyz")
    params = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert params["scope"] == [READONLY_SCOPE]
    assert params["access_type"] == ["offline"]
    assert params["redirect_uri"] == ["http://127.0.0.1:8765/"]
    assert params["state"] == ["state-xyz"]
    # The full read/write scope must never appear.
    assert "auth/webmasters " not in url
    assert not READONLY_SCOPE.endswith("auth/webmasters")
