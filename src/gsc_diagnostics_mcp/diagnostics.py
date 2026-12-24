"""Pure diagnostic maths over Google Search Console rows.

Nothing in this module touches the network, credentials or the clock except
where a date is passed in. Every function takes plain row dicts in the shape
the Search Analytics API returns (``keys`` plus ``clicks``, ``impressions``,
``ctr`` and ``position``) and returns plain dicts, so the maths is fully
unit-testable with fixture data.

Design rules:

- No invented industry benchmarks. Where a comparison CTR is needed it comes
  from the site's *own* rows (a median), and the result says so.
- Heuristics are labelled as heuristics in the output (``method`` fields), so
  an AI assistant quoting a number can also quote how it was derived.
- Zero-impression and missing-period rows never divide by zero; percentages
  that cannot be computed are ``None``, not a made-up number.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date, timedelta
from typing import Any, Iterable

Row = dict[str, Any]

# Search Console data typically lags 2-3 days; ending a window "today" would
# compare a partial period against a full one.
DEFAULT_DATA_LAG_DAYS = 3


# --------------------------------------------------------------------- helpers


def _num(row: Row, field: str) -> float:
    value = row.get(field, 0)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _key(row: Row, index: int = 0) -> str:
    keys = row.get("keys") or []
    if index < len(keys) and keys[index] is not None:
        return str(keys[index])
    return ""


def _median(values: Iterable[float]) -> float | None:
    vals = sorted(values)
    if not vals:
        return None
    return float(statistics.median(vals))


def _pct_change(current: float, previous: float) -> float | None:
    """Percentage change, or None when the base is zero (undefined, not 0%)."""
    if previous == 0:
        return None
    return round((current - previous) / previous * 100, 1)


def _round(value: float | None, digits: int = 4) -> float | None:
    return None if value is None else round(value, digits)


def date_window(
    today: date, days: int = 28, lag_days: int = DEFAULT_DATA_LAG_DAYS
) -> tuple[date, date, date, date]:
    """Return (start, end, previous_start, previous_end) for a period comparison.

    The current period ends ``lag_days`` before ``today`` to allow for Search
    Console's reporting lag. The previous period is the same length,
    immediately before it, with no gap and no overlap.
    """
    if days < 1:
        raise ValueError("days must be at least 1")
    if lag_days < 0:
        raise ValueError("lag_days cannot be negative")
    end = today - timedelta(days=lag_days)
    start = end - timedelta(days=days - 1)
    previous_end = start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=days - 1)
    return start, end, previous_start, previous_end


def summarise(rows: list[Row]) -> dict[str, Any]:
    """Totals plus impression-weighted average position for a set of rows."""
    clicks = sum(_num(r, "clicks") for r in rows)
    impressions = sum(_num(r, "impressions") for r in rows)
    weighted_position = sum(
        _num(r, "position") * _num(r, "impressions") for r in rows
    )
    return {
        "rows": len(rows),
        "clicks": int(clicks),
        "impressions": int(impressions),
        "ctr": _round(clicks / impressions) if impressions else None,
        "avg_position": (
            _round(weighted_position / impressions, 2) if impressions else None
        ),
    }


# ------------------------------------------------------------ striking distance


def striking_distance(
    rows: list[Row],
    *,
    min_position: float = 4.0,
    max_position: float = 15.0,
    min_impressions: int = 50,
    limit: int = 25,
) -> dict[str, Any]:
    """Queries ranking just off page one / low on it, ranked by opportunity.

    A query qualifies when its average position is between ``min_position``
    and ``max_position`` inclusive and it has at least ``min_impressions``.

    Opportunity is estimated extra clicks if the query earned the site's own
    median CTR for top-3 positions (computed from these same rows, needing at
    least three such rows). When there is not enough top-3 data, ranking falls
    back to impressions weighted by closeness to position 1, and the output
    says which method was used. Either way this is a prioritisation heuristic,
    not a forecast: moving up also changes impressions and query mix.
    """
    if min_position < 1 or max_position < min_position:
        raise ValueError("require 1 <= min_position <= max_position")

    top3_ctrs = [
        _num(r, "ctr")
        for r in rows
        if 0 < _num(r, "position") <= 3 and _num(r, "impressions") > 0
    ]
    target_ctr = _median(top3_ctrs) if len(top3_ctrs) >= 3 else None

    findings: list[dict[str, Any]] = []
    for row in rows:
        position = _num(row, "position")
        impressions = _num(row, "impressions")
        if not (min_position <= position <= max_position):
            continue
        if impressions < min_impressions or impressions == 0:
            continue
        ctr = _num(row, "ctr")
        if target_ctr is not None:
            opportunity = impressions * max(0.0, target_ctr - ctr)
        else:
            # Fallback: nearer the top and more impressions = more upside.
            opportunity = impressions * (max_position + 1 - position) / max_position
        findings.append(
            {
                "query": _key(row),
                "clicks": int(_num(row, "clicks")),
                "impressions": int(impressions),
                "ctr": _round(ctr),
                "position": _round(position, 2),
                "estimated_extra_clicks": _round(opportunity, 1),
            }
        )

    findings.sort(
        key=lambda f: (f["estimated_extra_clicks"], f["impressions"]), reverse=True
    )
    return {
        "method": (
            "estimated_extra_clicks = impressions x (site's own median CTR at "
            "positions 1-3 minus this query's CTR). Heuristic for "
            "prioritisation, not a forecast."
            if target_ctr is not None
            else "Not enough top-3 rows to derive the site's own CTR, so "
            "ranking falls back to impressions weighted by closeness to "
            "position 1. Heuristic for prioritisation, not a forecast."
        ),
        "target_ctr": _round(target_ctr),
        "target_ctr_sample_rows": len(top3_ctrs),
        "filters": {
            "min_position": min_position,
            "max_position": max_position,
            "min_impressions": min_impressions,
        },
        "queries": findings[:limit],
    }


# ------------------------------------------------------------------ page decay


def page_decay(
    current_rows: list[Row],
    previous_rows: list[Row],
    *,
    min_previous_clicks: int = 10,
    limit: int = 25,
) -> dict[str, Any]:
    """Pages that lost clicks versus the previous period, biggest loss first.

    Rows are page-dimension rows for two equal-length periods. A page present
    before and absent now is reported as ``lost`` (Search Console omits
    zero rows, so absence is treated as zero - see README limitations). A page
    absent before is ``new`` and is counted in the summary but not ranked as
    decay. ``clicks_change_pct`` is ``None`` when the previous base is zero.
    """
    current = {_key(r): r for r in current_rows if _key(r)}
    previous = {_key(r): r for r in previous_rows if _key(r)}

    findings: list[dict[str, Any]] = []
    new_pages = 0
    for page in sorted(set(current) | set(previous)):
        cur = current.get(page)
        prev = previous.get(page)
        if prev is None:
            new_pages += 1
            continue
        prev_clicks = _num(prev, "clicks")
        if prev_clicks < min_previous_clicks:
            continue
        cur_clicks = _num(cur, "clicks") if cur else 0.0
        if cur_clicks >= prev_clicks:
            continue
        cur_impressions = _num(cur, "impressions") if cur else 0.0
        prev_impressions = _num(prev, "impressions")
        findings.append(
            {
                "page": page,
                "status": "lost" if cur is None else "declined",
                "clicks": int(cur_clicks),
                "previous_clicks": int(prev_clicks),
                "clicks_change": int(cur_clicks - prev_clicks),
                "clicks_change_pct": _pct_change(cur_clicks, prev_clicks),
                "impressions": int(cur_impressions),
                "previous_impressions": int(prev_impressions),
                "impressions_change_pct": _pct_change(
                    cur_impressions, prev_impressions
                ),
                "position": _round(_num(cur, "position"), 2) if cur else None,
                "previous_position": _round(_num(prev, "position"), 2),
            }
        )

    findings.sort(key=lambda f: f["clicks_change"])  # biggest loss first
    cur_summary = summarise(current_rows)
    prev_summary = summarise(previous_rows)
    return {
        "method": (
            "Equal-length period comparison by page. Pages absent from the "
            "current period are treated as zero clicks, because Search "
            "Console omits zero rows."
        ),
        "summary": {
            "current": cur_summary,
            "previous": prev_summary,
            "clicks_change": cur_summary["clicks"] - prev_summary["clicks"],
            "clicks_change_pct": _pct_change(
                cur_summary["clicks"], prev_summary["clicks"]
            ),
            "new_pages": new_pages,
            "declining_pages": len(findings),
        },
        "filters": {"min_previous_clicks": min_previous_clicks},
        "pages": findings[:limit],
    }


# ----------------------------------------------------------- CTR underperformers


def _position_band(position: float) -> str | None:
    if position < 1:
        return None
    if position <= 1.5:
        return "1"
    if position <= 2.5:
        return "2"
    if position <= 3.5:
        return "3"
    if position <= 5.5:
        return "4-5"
    if position <= 10.5:
        return "6-10"
    if position <= 20.5:
        return "11-20"
    return "21+"


def ctr_underperformers(
    rows: list[Row],
    *,
    min_impressions: int = 100,
    min_band_rows: int = 5,
    threshold_ratio: float = 0.7,
    limit: int = 25,
) -> dict[str, Any]:
    """Queries whose CTR is well below the site's own median for that position.

    The comparison is deliberately internal: each query is judged against the
    median CTR of *this site's* queries in the same position band, never an
    industry benchmark table. Bands with fewer than ``min_band_rows`` queries
    are skipped rather than judged on thin data. A query is flagged when its
    CTR is below ``threshold_ratio`` x its band median. This is a heuristic:
    branded vs generic intent, SERP features and query mix all move CTR, so a
    flag means "look at the title/snippet", not "the title is wrong".
    """
    if not 0 < threshold_ratio < 1:
        raise ValueError("threshold_ratio must be between 0 and 1")

    bands: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        band = _position_band(_num(row, "position"))
        # Only rows with enough impressions shape the band median; a query
        # with 3 impressions should not move the site's own benchmark.
        if band and _num(row, "impressions") >= min_impressions:
            bands[band].append(_num(row, "ctr"))
    band_medians = {
        band: _median(ctrs)
        for band, ctrs in bands.items()
        if len(ctrs) >= min_band_rows
    }

    findings: list[dict[str, Any]] = []
    for row in rows:
        impressions = _num(row, "impressions")
        if impressions < min_impressions or impressions == 0:
            continue
        band = _position_band(_num(row, "position"))
        median_ctr = band_medians.get(band) if band else None
        if not median_ctr:  # missing band, thin band, or median CTR of zero
            continue
        ctr = _num(row, "ctr")
        if ctr >= threshold_ratio * median_ctr:
            continue
        findings.append(
            {
                "query": _key(row),
                "clicks": int(_num(row, "clicks")),
                "impressions": int(impressions),
                "ctr": _round(ctr),
                "position": _round(_num(row, "position"), 2),
                "position_band": band,
                "site_median_ctr_for_band": _round(median_ctr),
                "ctr_vs_median_ratio": _round(ctr / median_ctr, 2),
                "estimated_missing_clicks": _round(
                    impressions * (median_ctr - ctr), 1
                ),
            }
        )

    findings.sort(key=lambda f: f["estimated_missing_clicks"], reverse=True)
    return {
        "method": (
            "Each query is compared with the median CTR of this site's own "
            "queries in the same position band (no external benchmarks). "
            f"Flagged below {threshold_ratio:.0%} of that median. Heuristic: "
            "intent, SERP features and query mix also affect CTR."
        ),
        "band_median_ctr": {
            band: _round(median) for band, median in sorted(band_medians.items())
        },
        "band_row_counts": {band: len(ctrs) for band, ctrs in sorted(bands.items())},
        "filters": {
            "min_impressions": min_impressions,
            "min_band_rows": min_band_rows,
            "threshold_ratio": threshold_ratio,
        },
        "queries": findings[:limit],
    }


# --------------------------------------------------------- query cannibalisation


def query_cannibalisation(
    rows: list[Row],
    *,
    min_total_clicks: int = 20,
    min_second_page_share: float = 0.2,
    limit: int = 25,
) -> dict[str, Any]:
    """Queries where two or more pages split the clicks between them.

    Rows must be query+page dimension rows. A query is flagged when at least
    two pages earn clicks for it, total clicks reach ``min_total_clicks``, and
    the second page takes at least ``min_second_page_share`` of those clicks -
    below that share one page clearly owns the query and the other is noise.
    Splitting is not automatically bad (a product page and a guide can both
    deserve to rank); the flag means "decide which page should win".
    """
    if not 0 <= min_second_page_share <= 0.5:
        raise ValueError("min_second_page_share must be between 0 and 0.5")

    by_query: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        query, page = _key(row, 0), _key(row, 1)
        if query and page:
            by_query[query].append(row)

    findings: list[dict[str, Any]] = []
    for query, query_rows in by_query.items():
        pages = [
            {
                "page": _key(r, 1),
                "clicks": int(_num(r, "clicks")),
                "impressions": int(_num(r, "impressions")),
                "ctr": _round(_num(r, "ctr")),
                "position": _round(_num(r, "position"), 2),
            }
            for r in query_rows
            if _num(r, "clicks") > 0
        ]
        if len(pages) < 2:
            continue
        total_clicks = sum(p["clicks"] for p in pages)
        if total_clicks < min_total_clicks or total_clicks == 0:
            continue
        pages.sort(key=lambda p: p["clicks"], reverse=True)
        second_share = pages[1]["clicks"] / total_clicks
        if second_share < min_second_page_share:
            continue
        for page in pages:
            page["click_share"] = _round(page["clicks"] / total_clicks, 3)
        findings.append(
            {
                "query": query,
                "total_clicks": total_clicks,
                "total_impressions": sum(p["impressions"] for p in pages),
                "page_count": len(pages),
                "second_page_click_share": _round(second_share, 3),
                "pages": pages,
            }
        )

    findings.sort(
        key=lambda f: (f["second_page_click_share"], f["total_clicks"]),
        reverse=True,
    )
    return {
        "method": (
            "Query+page rows grouped by query. Flagged when 2+ pages earn "
            f"clicks, total clicks >= {min_total_clicks}, and the second page "
            f"takes >= {min_second_page_share:.0%} of clicks. Splitting is not "
            "automatically bad; it means decide which page should win."
        ),
        "filters": {
            "min_total_clicks": min_total_clicks,
            "min_second_page_share": min_second_page_share,
        },
        "queries": findings[:limit],
    }
