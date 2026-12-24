"""The read-only guarantee is structural: write code does not exist here.

These tests scan the package source rather than importing the MCP server, so
they run without the mcp dependency installed and fail loudly if anyone ever
adds a write path.
"""

import re
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "gsc_diagnostics_mcp"
SOURCE = {p.name: p.read_text() for p in PACKAGE.glob("*.py")}
ALL_SOURCE = "\n".join(SOURCE.values())


def test_only_six_tools_defined():
    tools = re.findall(r'@_tool\("([a-z_]+)"\)', SOURCE["server.py"])
    assert sorted(tools) == [
        "gsc_ctr_underperformers",
        "gsc_list_sites",
        "gsc_page_decay",
        "gsc_query_cannibalisation",
        "gsc_query_performance",
        "gsc_striking_distance",
    ]


def test_no_write_endpoints_or_verbs():
    # Search Analytics query is a read despite POST; everything else write-y
    # must be absent: no sitemap submission, no site add/remove, no indexing.
    for forbidden in [
        "/sitemaps",
        "urlInspection",
        "urlNotifications",
        '"PUT"',
        '"DELETE"',
        '"PATCH"',
        "method=\"PUT\"",
        "method=\"DELETE\"",
    ]:
        assert forbidden not in ALL_SOURCE, forbidden


def test_only_readonly_scope_anywhere():
    scopes = re.findall(r"https://www\.googleapis\.com/auth/[a-z.]+", ALL_SOURCE)
    assert scopes, "expected the readonly scope to be present"
    assert set(scopes) == {"https://www.googleapis.com/auth/webmasters.readonly"}


def test_no_credential_logging_or_file_writes():
    for forbidden in ["print(config", "print(self._config", ".write_text("]:
        assert forbidden not in SOURCE["client.py"], forbidden
        assert forbidden not in SOURCE["config.py"], forbidden


def test_raw_query_tool_is_capped():
    # The raw tool must stay a follow-up aid, not a bulk export route.
    assert "le=1000" in SOURCE["server.py"]
