"""Read-only Google Search Console diagnostics MCP server.

    search-console-diagnostics-mcp            run over stdio
    search-console-diagnostics-mcp auth       mint a read-only refresh token (local, once)
    search-console-diagnostics-mcp check      verify credentials by listing sites
    search-console-diagnostics-mcp serve-http run over Streamable HTTP on $PORT,
                                              requiring $MCP_API_KEY
"""

from __future__ import annotations

import sys


def _check() -> int:
    from .client import SearchConsoleClient
    from .config import load_config

    try:
        sites = SearchConsoleClient(load_config()).list_sites()
    except Exception as exc:  # noqa: BLE001 - report, do not traceback with secrets
        print(f"Search Console: FAILED - {exc}")
        return 1
    print(f"Search Console: OK ({len(sites)} properties readable)")
    for site in sites:
        print(f"  {site['site_url']} ({site['permission_level']})")
    return 0


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd == "auth":
        from .auth import run_auth

        sys.exit(run_auth())
    if cmd == "check":
        sys.exit(_check())
    if cmd == "serve-http":
        from .http import run

        run()
        return
    if cmd in ("serve", "stdio"):
        from .server import server

        server.run("stdio")
        return
    print(__doc__)
    sys.exit(2)


if __name__ == "__main__":
    main()
