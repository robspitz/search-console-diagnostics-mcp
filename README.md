# search-console-diagnostics-mcp

An [MCP](https://modelcontextprotocol.io) server that lets an AI assistant
diagnose your **Google Search Console** data - and nothing else. It is
read-only by construction: the only OAuth scope it ever requests is
`https://www.googleapis.com/auth/webmasters.readonly`, so Google itself
refuses writes. There is no code here to submit sitemaps, request indexing,
add sites or change settings.

Plain Search Console wrappers already exist, including Google's own. This
server exists because raw rows are not the hard part - knowing which rows
matter is. Each diagnostic tool fetches the data it needs and returns a
ranked finding with its method attached, so an assistant quoting a number
can also say how it was derived.

Two design rules run through every tool:

- **No invented benchmarks.** Where a comparison CTR is needed, it comes from
  the site's *own* queries (a median), never an industry table. A small site
  is judged against itself, not against Wikipedia.
- **Heuristics are labelled as heuristics.** Estimates are for
  prioritisation, not forecasts, and every result says so in its `method`
  field.

## Tools

| Tool | Question it answers |
| --- | --- |
| `gsc_list_sites` | Which properties can this account read? |
| `gsc_striking_distance` | Which queries rank around positions 4-15 with the most click upside if they moved up? |
| `gsc_page_decay` | Which pages lost the most clicks versus the previous period - and was it ranking or demand? |
| `gsc_ctr_underperformers` | Which queries earn far less CTR than this site's own median at a similar position? Title/snippet review list. |
| `gsc_query_cannibalisation` | Where are two or more pages splitting clicks for the same query? |
| `gsc_query_performance` | Limited raw query (max 1,000 rows) for drilling into a finding. |

All periods default to 28 days, ending 3 days ago to allow for Search
Console's reporting lag, and comparisons use the equal-length period
immediately before.

### Example prompts

- "Why did clicks drop this month? Which pages lost the most?"
- "What are our best striking-distance queries on the main site?"
- "Which titles should I rewrite first based on CTR at their position?"
- "Are any pages cannibalising each other?"
- "Show me query performance by device for the last 90 days."

### Sample output (fictional)

The numbers below are invented to show the shape of a result. They are not
from any real site.

```json
{
  "site_url": "sc-domain:example.com",
  "period": { "start": "2026-11-24", "end": "2026-12-21" },
  "method": "estimated_extra_clicks = impressions x (site's own median CTR at positions 1-3 minus this query's CTR). Heuristic for prioritisation, not a forecast.",
  "target_ctr": 0.2,
  "queries": [
    {
      "query": "growth experiment planner",
      "clicks": 20,
      "impressions": 1000,
      "ctr": 0.02,
      "position": 6.4,
      "estimated_extra_clicks": 180.0
    }
  ]
}
```

## Setup

You need a Google account with access to at least one Search Console
property, and Python 3.12+ with [uv](https://docs.astral.sh/uv/).

### 1. Google Cloud project and OAuth client

1. In [Google Cloud Console](https://console.cloud.google.com), create or
   pick a project.
2. Enable the **Google Search Console API** (APIs & Services > Library).
3. Configure the OAuth consent screen (External is fine for personal use;
   add yourself as a test user while it is unpublished).
4. Create an OAuth client ID of type **Desktop app**. Note the client ID
   and client secret.

### 2. Mint a read-only refresh token

```bash
git clone https://github.com/robspitz/search-console-diagnostics-mcp.git
cd search-console-diagnostics-mcp
uv run search-console-diagnostics-mcp auth
```

This opens Google's consent screen - check it asks for read-only Search
Console access and nothing else - catches the redirect on `127.0.0.1`, and
prints a refresh token to your terminal once. It is never written to a file.
Store it with the client ID and secret in your host's secret store (see
`.env.example` for variable names). Never commit any of the three.

> Note: while an OAuth consent screen is in "Testing" mode, Google expires
> refresh tokens after 7 days. Publish the consent screen (no verification
> is needed for personal use with a sensitive-but-not-restricted scope like
> this one in most cases) or expect to re-run `auth` weekly.

### 3. Verify and connect

```bash
export GOOGLE_CLIENT_ID=... GOOGLE_CLIENT_SECRET=... GOOGLE_REFRESH_TOKEN=...
uv run search-console-diagnostics-mcp check   # lists readable properties
```

Then add it to your MCP client as a stdio server, passing the same variables
through your client's environment config. For example, with Claude Code:

```bash
claude mcp add --scope user search-console-diagnostics \
  --env GOOGLE_CLIENT_ID=... \
  --env GOOGLE_CLIENT_SECRET=... \
  --env GOOGLE_REFRESH_TOKEN=... \
  --env GSC_DEFAULT_SITE=sc-domain:example.com \
  -- uv run --directory /path/to/search-console-diagnostics-mcp search-console-diagnostics-mcp
```

`GSC_DEFAULT_SITE` is optional; without it, pass `site_url` to each tool.

## Host it remotely

Remote MCP clients need an HTTPS endpoint.
`search-console-diagnostics-mcp serve-http` serves stateless Streamable HTTP
on `$PORT` (default 8080), at both `/` and `/mcp`, and refuses any request
without the API key in `$MCP_API_KEY` (at least 32 characters). Failed auth
is rate limited: 10 failures per IP in 5 minutes, then HTTP 429.
`GET /healthz` is open for health checks. Clients authenticate with either
`Authorization: Bearer <key>` or `X-API-Key: <key>`.

### Deploy to Fly.io

```bash
cp fly.example.toml fly.toml    # set your app name; example region is London (lhr)
fly apps create <your-app-name>
python3 -c "import secrets; print('gscmcp_' + secrets.token_urlsafe(32))"  # your API key
fly secrets set GOOGLE_CLIENT_ID=... GOOGLE_CLIENT_SECRET=... \
  GOOGLE_REFRESH_TOKEN=... MCP_API_KEY=<your-api-key> \
  GSC_DEFAULT_SITE=sc-domain:example.com
fly deploy
```

The example config scales to zero when idle, so it costs roughly nothing
between questions; the first request after idle takes a few seconds. Never
commit your real `fly.toml` - it is git-ignored. Other hosts work the same
way: run the `Dockerfile` and set the same variables.

## Configuration

| Variable | Purpose |
| --- | --- |
| `GOOGLE_CLIENT_ID` | OAuth client ID (Desktop app type) |
| `GOOGLE_CLIENT_SECRET` | OAuth client secret |
| `GOOGLE_REFRESH_TOKEN` | Refresh token minted by the `auth` command, read-only scope |
| `GSC_DEFAULT_SITE` | Optional default property, e.g. `sc-domain:example.com` |
| `MCP_API_KEY` | Required by `serve-http`. At least 32 characters |
| `PORT` | Port for `serve-http`. Default `8080` |

Credentials are read from environment variables only - never from files in
this repository - and are never logged or included in error messages.

## Security

Read-only does not mean risk-free. This server can read your search
performance data, which is commercially sensitive for many sites, so treat
the refresh token and `MCP_API_KEY` like passwords:

- The OAuth grant is `webmasters.readonly` only. Even a compromised server
  cannot change anything in Search Console; Google enforces that.
- Revoke access any time at
  [myaccount.google.com/permissions](https://myaccount.google.com/permissions),
  or by deleting the OAuth client.
- The HTTP transport requires a long API key, rate-limits failed attempts,
  refuses cross-site browser origins, and sends `no-store` headers.
- Error messages deliberately omit response bodies and credential details.

## Limitations

- **Data lag.** Search Console data trails real time by roughly 2-3 days,
  so periods here end 3 days ago. "Today" comparisons would be misleading.
- **Anonymised queries.** Google withholds low-volume queries, so query rows
  never sum to the property total, and small sites get thinner diagnostics.
- **Row limits.** The API caps a request at 25,000 rows; diagnostic tools
  fetch up to 5,000-10,000 and the raw tool 1,000. Very large sites will see
  the top slice, not everything - findings say how many rows were fetched.
- **Absence means zero.** Search Console omits zero rows, so a page missing
  from the current period is treated as zero clicks in `gsc_page_decay`. A
  page that dropped below Google's reporting threshold looks "lost".
- **Position is an average** across devices, countries and SERP layouts.
  Averages hide distribution; treat position bands as approximate.
- **Estimates are heuristics.** CTR gaps reflect intent, SERP features and
  query mix, not just title quality. Cannibalisation is sometimes correct.
  The tools prioritise where to look; they do not prove causation.

## Development

The diagnostic maths lives in `diagnostics.py` as pure functions over row
dicts, separated from the HTTP client, so it is unit-tested with fixture
data - no credentials, no network:

```bash
uv run pytest
```

Tests cover position boundaries, zero-impression rows, period comparison,
thin-band and zero-median CTR cases, cannibalisation thresholds, the
read-only scope in every auth request, credential-free error messages, and
a structural check that no write endpoint exists in the package.

## Licence

MIT - see [LICENSE](LICENSE). Built by
[Rob Spitz](https://robspitz.com) as part of Rob Spitz Labs, alongside a
companion read-only [iCloud MCP server](https://github.com/robspitz/icloud-readonly-mcp).
