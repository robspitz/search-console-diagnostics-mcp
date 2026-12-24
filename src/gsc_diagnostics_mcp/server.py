"""MCP server exposing read-only Search Console diagnostics.

Six read tools exist and nothing else. There is no tool - and no underlying
function - that submits sitemaps, requests indexing, adds sites or changes
settings, and the OAuth scope is ``webmasters.readonly``, so Google enforces
the read-only boundary server-side too.

The diagnostic tools are deliberately opinionated: each fetches the rows it
needs and returns a ranked, explained finding rather than raw API output.
One limited raw query tool is included for follow-up questions.
"""

from __future__ import annotations

import functools
from datetime import date
from typing import Annotated, Any, Callable, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

try:  # ToolAnnotations location differs across mcp releases
    from mcp.types import ToolAnnotations
except ImportError:  # pragma: no cover
    ToolAnnotations = None  # type: ignore[assignment]

from . import diagnostics
from .client import SearchConsoleClient, SearchConsoleError
from .config import CredentialsMissing, load_config

server = MCPServer(
    name="search-console-diagnostics",
    instructions=(
        "Read-only Google Search Console diagnostics for the user's verified "
        "sites. Prefer the diagnostic tools (striking distance, page decay, "
        "CTR underperformers, query cannibalisation) over the raw query tool. "
        "Every result includes a 'method' note: quote it when presenting "
        "estimates, which are heuristics, not forecasts. Comparisons use the "
        "site's own data, never industry benchmarks. Data lags about 3 days "
        "and low-volume queries are anonymised by Google, so totals will not "
        "always reconcile. This server is READ-ONLY: it cannot submit "
        "sitemaps, request indexing or change any Search Console setting."
    ),
)

READ = (
    ToolAnnotations(readOnlyHint=True, openWorldHint=True)
    if ToolAnnotations is not None
    else None
)

F = TypeVar("F", bound=Callable[..., Any])

_client: SearchConsoleClient | None = None


def _get_client() -> SearchConsoleClient:
    global _client
    if _client is None:
        _client = SearchConsoleClient(load_config())
    return _client


def _errors(fn: F) -> F:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except (SearchConsoleError, CredentialsMissing, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    return wrapper  # type: ignore[return-value]


def _tool(name: str) -> Callable[[F], F]:
    if READ is not None:
        return server.tool(name=name, annotations=READ)
    return server.tool(name=name)


SiteUrl = Annotated[
    str | None,
    Field(
        description=(
            "Search Console property, e.g. 'sc-domain:example.com' or "
            "'https://www.example.com/'. Omit to use GSC_DEFAULT_SITE; "
            "see gsc_list_sites."
        )
    ),
]
Days = Annotated[
    int, Field(ge=1, le=480, description="Period length in days. Default 28.")
]
Limit = Annotated[int, Field(ge=1, le=100, description="Max findings to return.")]


def _resolve_site(site_url: str | None) -> str:
    site = (site_url or load_config().default_site or "").strip()
    if not site:
        raise ToolError(
            "No site given and GSC_DEFAULT_SITE is not set. "
            "Call gsc_list_sites and pass site_url."
        )
    return site


def _window(days: int) -> tuple[date, date, date, date]:
    return diagnostics.date_window(date.today(), days=days)


def _meta(site: str, start: date, end: date, rows: int) -> dict[str, Any]:
    return {
        "site_url": site,
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "rows_fetched": rows,
        "note": (
            "Period ends 3 days ago to allow for Search Console data lag. "
            "Anonymised low-volume queries are excluded by Google."
        ),
    }


@_tool("gsc_list_sites")
@_errors
def gsc_list_sites() -> list[dict[str, Any]]:
    """List Search Console properties this account can read, with permission level."""
    return _get_client().list_sites()


@_tool("gsc_striking_distance")
@_errors
def gsc_striking_distance(
    site_url: SiteUrl = None,
    days: Days = 28,
    min_position: Annotated[float, Field(ge=1, le=50)] = 4.0,
    max_position: Annotated[float, Field(ge=1, le=100)] = 15.0,
    min_impressions: Annotated[int, Field(ge=0)] = 50,
    limit: Limit = 25,
) -> dict[str, Any]:
    """Queries ranking around positions 4-15, ranked by estimated click opportunity.

    Opportunity uses the site's own median CTR at positions 1-3, not an
    industry benchmark. These are the queries where a better page or title
    has the most plausible upside.
    """
    site = _resolve_site(site_url)
    start, end, _, _ = _window(days)
    rows = _get_client().query_performance(
        site, start.isoformat(), end.isoformat(), ["query"], row_limit=5000
    )
    result = diagnostics.striking_distance(
        rows,
        min_position=min_position,
        max_position=max_position,
        min_impressions=min_impressions,
        limit=limit,
    )
    return {**_meta(site, start, end, len(rows)), **result}


@_tool("gsc_page_decay")
@_errors
def gsc_page_decay(
    site_url: SiteUrl = None,
    days: Days = 28,
    min_previous_clicks: Annotated[int, Field(ge=0)] = 10,
    limit: Limit = 25,
) -> dict[str, Any]:
    """Pages that lost the most clicks versus the previous equal-length period.

    Answers "why did clicks drop?" at page level: biggest absolute losses
    first, with impressions and position movement alongside so a ranking drop
    can be told apart from a demand drop.
    """
    site = _resolve_site(site_url)
    start, end, prev_start, prev_end = _window(days)
    client = _get_client()
    current = client.query_performance(
        site, start.isoformat(), end.isoformat(), ["page"], row_limit=5000
    )
    previous = client.query_performance(
        site, prev_start.isoformat(), prev_end.isoformat(), ["page"], row_limit=5000
    )
    result = diagnostics.page_decay(
        current, previous, min_previous_clicks=min_previous_clicks, limit=limit
    )
    meta = _meta(site, start, end, len(current) + len(previous))
    meta["previous_period"] = {
        "start": prev_start.isoformat(),
        "end": prev_end.isoformat(),
    }
    return {**meta, **result}


@_tool("gsc_ctr_underperformers")
@_errors
def gsc_ctr_underperformers(
    site_url: SiteUrl = None,
    days: Days = 28,
    min_impressions: Annotated[int, Field(ge=0)] = 100,
    limit: Limit = 25,
) -> dict[str, Any]:
    """Queries whose CTR is well below this site's own median for that position band.

    No external benchmarks: each query is judged against the site's other
    queries at a similar position. Flagged queries are title/snippet review
    candidates, ranked by estimated missing clicks.
    """
    site = _resolve_site(site_url)
    start, end, _, _ = _window(days)
    rows = _get_client().query_performance(
        site, start.isoformat(), end.isoformat(), ["query"], row_limit=5000
    )
    result = diagnostics.ctr_underperformers(
        rows, min_impressions=min_impressions, limit=limit
    )
    return {**_meta(site, start, end, len(rows)), **result}


@_tool("gsc_query_cannibalisation")
@_errors
def gsc_query_cannibalisation(
    site_url: SiteUrl = None,
    days: Days = 28,
    min_total_clicks: Annotated[int, Field(ge=0)] = 20,
    limit: Limit = 25,
) -> dict[str, Any]:
    """Queries where two or more pages split the clicks between them.

    Flagged when the second page takes at least 20% of the query's clicks.
    Splitting is not automatically bad; it means decide which page should win.
    """
    site = _resolve_site(site_url)
    start, end, _, _ = _window(days)
    rows = _get_client().query_performance(
        site, start.isoformat(), end.isoformat(), ["query", "page"], row_limit=10000
    )
    result = diagnostics.query_cannibalisation(
        rows, min_total_clicks=min_total_clicks, limit=limit
    )
    return {**_meta(site, start, end, len(rows)), **result}


@_tool("gsc_query_performance")
@_errors
def gsc_query_performance(
    site_url: SiteUrl = None,
    days: Days = 28,
    dimensions: Annotated[
        list[str] | None,
        Field(description="Any of: query, page, country, device, date, searchAppearance."),
    ] = None,
    row_limit: Annotated[int, Field(ge=1, le=1000)] = 100,
) -> dict[str, Any]:
    """Limited raw Search Analytics query for follow-up questions.

    Capped at 1000 rows on purpose: the diagnostic tools are the point of
    this server. Use this to drill into a specific finding.
    """
    site = _resolve_site(site_url)
    start, end, _, _ = _window(days)
    rows = _get_client().query_performance(
        site,
        start.isoformat(),
        end.isoformat(),
        dimensions or ["query"],
        row_limit=row_limit,
    )
    return {
        **_meta(site, start, end, len(rows)),
        "summary": diagnostics.summarise(rows),
        "rows": rows,
    }
