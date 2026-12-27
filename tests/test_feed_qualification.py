from datetime import date, timedelta
from decimal import Decimal

from trader.qualification import _delta, _p95, cohort, summarize, window


def test_calendar_skips_half_day_and_holidays_in_frozen_cohort():
    selected = cohort(date(2024, 11, 27))
    assert selected[:2] == ["2024-11-27", "2024-12-02"]
    assert len(selected) == len(set(selected)) == 20
    assert window(date(2024, 11, 28)) is None
    opened, closed = window(date(2024, 11, 29))
    assert closed - opened == timedelta(minutes=210)
    assert opened.hour == 14
    assert window(date(2024, 7, 1))[0].hour == 13


def test_empty_coverage_cannot_pass_or_count_as_mutual_agreement():
    report = summarize([], [], [], 20, 1, set())
    assert report["status"] == "Inconclusive"
    assert report["signal_pct"] is report["missing_pct"] is None
    assert report["vwap_bps"] is None


def test_nearest_rank_and_signed_basis_points():
    assert _p95([]) is None
    assert _p95(range(1, 101)) == 95
    assert _delta(Decimal("99.99"), Decimal("100.00")) == -1
