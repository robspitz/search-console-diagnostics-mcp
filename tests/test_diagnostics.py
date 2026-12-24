"""Fixture-data tests for the pure diagnostic maths. No network, no credentials."""

from datetime import date

import pytest
from conftest import row

from gsc_diagnostics_mcp import diagnostics as d


# ------------------------------------------------------------------ date window


def test_date_window_applies_lag_and_equal_previous_period():
    start, end, prev_start, prev_end = d.date_window(date(2026, 12, 24), days=28)
    assert end == date(2026, 12, 21)  # 3-day reporting lag
    assert start == date(2026, 11, 24)
    assert prev_end == date(2026, 11, 23)  # no gap, no overlap
    assert prev_start == date(2026, 10, 27)
    assert (end - start).days == (prev_end - prev_start).days == 27


def test_date_window_rejects_bad_inputs():
    with pytest.raises(ValueError):
        d.date_window(date(2026, 12, 24), days=0)
    with pytest.raises(ValueError):
        d.date_window(date(2026, 12, 24), lag_days=-1)


def test_summarise_zero_impressions_is_none_not_crash():
    summary = d.summarise([row("q", 0, 0, 5.0)])
    assert summary["ctr"] is None
    assert summary["avg_position"] is None


def test_summarise_weighted_position():
    summary = d.summarise([row("a", 10, 100, 2.0), row("b", 0, 300, 6.0)])
    assert summary["clicks"] == 10
    assert summary["impressions"] == 400
    assert summary["avg_position"] == 5.0  # impression-weighted, not (2+6)/2


# ------------------------------------------------------------ striking distance


def _top3():
    return [
        row("brand", 300, 1000, 1.2),   # ctr .30
        row("brand pricing", 200, 1000, 2.1),  # ctr .20
        row("brand login", 100, 1000, 2.8),    # ctr .10 -> median .20
    ]


def test_striking_distance_boundaries_and_ranking():
    rows = _top3() + [
        row("just above range", 90, 1000, 3.9),     # excluded: position < 4
        row("at lower bound", 20, 1000, 4.0),       # included, opp 180
        row("at upper bound", 5, 500, 15.0),        # included, opp 95
        row("just below range", 1, 5000, 15.1),     # excluded: position > 15
        row("too few impressions", 0, 49, 8.0),     # excluded: < 50
        row("zero impressions", 0, 0, 8.0),         # excluded, no crash
    ]
    result = d.striking_distance(rows)
    queries = [q["query"] for q in result["queries"]]
    assert queries == ["at lower bound", "at upper bound"]
    assert result["target_ctr"] == 0.2  # site's own top-3 median
    assert result["queries"][0]["estimated_extra_clicks"] == 180.0
    assert "own median CTR" in result["method"]


def test_striking_distance_fallback_without_top3_data():
    rows = [row("near", 10, 1000, 5.0), row("far", 10, 1000, 14.0)]
    result = d.striking_distance(rows)
    assert result["target_ctr"] is None
    assert "falls back" in result["method"]
    assert result["queries"][0]["query"] == "near"  # closer ranks first


def test_striking_distance_never_negative_opportunity():
    rows = _top3() + [row("already great ctr", 400, 1000, 6.0)]  # ctr .40 > .20
    result = d.striking_distance(rows)
    assert result["queries"][0]["estimated_extra_clicks"] == 0.0


def test_striking_distance_rejects_inverted_range():
    with pytest.raises(ValueError):
        d.striking_distance([], min_position=10, max_position=5)


# ------------------------------------------------------------------ page decay


def test_page_decay_ranks_biggest_loss_and_handles_lost_and_new():
    previous = [
        row("https://example.com/a", 100, 2000, 3.0),
        row("https://example.com/b", 50, 1000, 5.0),
        row("https://example.com/c", 30, 600, 4.0),   # will vanish entirely
        row("https://example.com/small", 5, 100, 9.0),  # below threshold
        row("https://example.com/grew", 10, 200, 8.0),
    ]
    current = [
        row("https://example.com/a", 60, 1800, 4.5),   # -40
        row("https://example.com/b", 45, 900, 5.2),    # -5
        row("https://example.com/small", 0, 50, 12.0),
        row("https://example.com/grew", 25, 300, 6.0),
        row("https://example.com/new", 12, 240, 7.0),  # new page
    ]
    result = d.page_decay(current, previous)
    pages = result["pages"]
    assert [p["page"] for p in pages] == [
        "https://example.com/a",
        "https://example.com/c",
        "https://example.com/b",
    ]
    assert pages[0]["clicks_change"] == -40
    assert pages[0]["clicks_change_pct"] == -40.0
    lost = pages[1]
    assert lost["status"] == "lost"
    assert lost["clicks"] == 0
    assert lost["clicks_change_pct"] == -100.0
    assert lost["position"] is None
    assert result["summary"]["new_pages"] == 1
    assert result["summary"]["declining_pages"] == 3


def test_page_decay_zero_previous_base_pct_is_none():
    # min_previous_clicks=0 lets a zero-base page through; pct must be None.
    previous = [row("https://example.com/z", 0, 0, 0.0)]
    current = [row("https://example.com/z", 0, 10, 9.0)]
    result = d.page_decay(current, previous, min_previous_clicks=0)
    assert result["pages"] == []  # no loss, so not reported
    assert result["summary"]["clicks_change_pct"] is None  # 0 base overall


def test_page_decay_empty_inputs():
    result = d.page_decay([], [])
    assert result["pages"] == []
    assert result["summary"]["clicks_change"] == 0


# ----------------------------------------------------------- CTR underperformers


def _band_rows(band_position, ctrs, impressions=1000):
    return [
        row(f"q-{band_position}-{i}", int(ctr * impressions), impressions, band_position)
        for i, ctr in enumerate(ctrs)
    ]


def test_ctr_underperformers_uses_site_median_per_band():
    rows = _band_rows(2.0, [0.20, 0.18, 0.22, 0.19, 0.21])  # band 2 median .20
    rows += [row("weak title", 50, 1000, 2.2)]   # ctr .05 = 25% of median
    rows += [row("fine title", 160, 1000, 2.4)]  # ctr .16 = 80% of median
    rows += [row("low volume", 1, 99, 2.1)]      # below min impressions
    result = d.ctr_underperformers(rows)
    assert [q["query"] for q in result["queries"]] == ["weak title"]
    flagged = result["queries"][0]
    # Median of the 7 qualifying band-2 CTRs (.05,.16,.18,.19,.20,.21,.22);
    # the 99-impression row is excluded from shaping the benchmark.
    assert flagged["site_median_ctr_for_band"] == 0.19
    assert flagged["estimated_missing_clicks"] == 140.0
    assert "no external benchmarks" in result["method"]


def test_ctr_underperformers_skips_thin_bands():
    # Only 3 rows in band 8: not enough to judge, however bad the CTR.
    rows = _band_rows(8.0, [0.10, 0.10, 0.001])
    result = d.ctr_underperformers(rows)
    assert result["queries"] == []
    assert "8" not in result["band_median_ctr"] or result["band_median_ctr"].get("6-10") is None


def test_ctr_underperformers_zero_median_band_skipped():
    rows = _band_rows(12.0, [0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    result = d.ctr_underperformers(rows)
    assert result["queries"] == []  # no division by a zero median


def test_ctr_underperformers_rejects_bad_threshold():
    with pytest.raises(ValueError):
        d.ctr_underperformers([], threshold_ratio=1.0)


# --------------------------------------------------------- query cannibalisation


def test_cannibalisation_flags_meaningful_split_only():
    rows = [
        row(["growth tool", "https://example.com/tool"], 60, 1000, 3.0),
        row(["growth tool", "https://example.com/guide"], 40, 900, 4.0),
        row(["owned query", "https://example.com/a"], 95, 1000, 2.0),
        row(["owned query", "https://example.com/b"], 5, 200, 9.0),  # 5% share
        row(["single page", "https://example.com/only"], 100, 1000, 1.5),
        row(["tiny split", "https://example.com/x"], 6, 100, 5.0),
        row(["tiny split", "https://example.com/y"], 4, 90, 6.0),  # < 20 clicks
        row(["no clicks split", "https://example.com/p"], 0, 500, 8.0),
        row(["no clicks split", "https://example.com/q"], 0, 400, 9.0),
    ]
    result = d.query_cannibalisation(rows)
    assert [q["query"] for q in result["queries"]] == ["growth tool"]
    flagged = result["queries"][0]
    assert flagged["second_page_click_share"] == 0.4
    assert flagged["pages"][0]["click_share"] == 0.6
    assert flagged["page_count"] == 2


def test_cannibalisation_threshold_boundary():
    rows = [
        row(["edge", "https://example.com/a"], 80, 1000, 3.0),
        row(["edge", "https://example.com/b"], 20, 500, 5.0),  # exactly 20%
    ]
    assert len(d.query_cannibalisation(rows)["queries"]) == 1
    assert d.query_cannibalisation(rows, min_second_page_share=0.21)["queries"] == []


def test_cannibalisation_rejects_bad_share():
    with pytest.raises(ValueError):
        d.query_cannibalisation([], min_second_page_share=0.9)
