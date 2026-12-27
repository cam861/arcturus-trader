"""Invariants over rules and arithmetic. No provider fixtures or account access."""

import json
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from uuid import uuid4

import pytest

from trader import analyst, reports, strategy


def test_first_breakout_at_completed_five_minute_boundary_only():
    opening = strategy.hours(date(2026, 5, 4))[0]
    for trigger in range(20, 76, 5):
        rows = []
        for minute in range(1, 81):
            rows.append(
                {
                    "at": opening + timedelta(minutes=minute - 1),
                    "complete": True,
                    "high": minute,
                    "close": 15 if minute < trigger else minute,
                }
            )
            assert strategy.breakout(rows) == (minute == trigger)
        assert strategy.continuous(rows, opening)
        assert not strategy.continuous(rows[1:], opening)
        rows[0]["complete"] = False
        assert not strategy.breakout(rows[:trigger])
        assert not strategy.continuous(rows, opening)


def test_fx_needs_a_real_conversion():
    assert strategy.fx_rate(None) is None
    for base in ("AUD", "USD"):
        assert strategy.fx_rate({"currency": base, "cash": []}) is None
        other, rate = ("AUD", "0.625") if base == "USD" else ("USD", "1.6")
        assert D(
            strategy.fx_rate({"currency": base, "cash": [{"currency": other, "fx_rate": rate}]})
        ) == D("1.6")


def test_ibkr_exchange_rate_when_ledger_has_only_aud():
    snapshot = {"currency": "AUD", "cash": [{"currency": "AUD", "fx_rate": "1"}]}
    for invalid in (None, "0", "-1", "NaN", "Infinity", "bad"):
        assert strategy.fx_rate({**snapshot, "usd_aud": invalid}) is None
    snapshot["usd_aud"] = "1.53463682"
    assert strategy.fx_rate(snapshot) == "1.53463682"
    snapshot["cash"].append({"currency": "USD", "fx_rate": "1.6"})
    assert strategy.fx_rate(snapshot) == "1.6"


def test_calendar_and_context_boundaries():
    assert strategy.hours(date(2026, 1, 1)) is None
    start, end = strategy.hours(date(2026, 11, 27))
    assert end - start == timedelta(hours=3, minutes=30)
    thresholds = {
        "samples": 5,
        "relative_volume": 1,
        "market_bps": 0,
        "sector_bps": 0,
        "vwap_distance_bps": 0,
        "spread_bps": 15,
    }
    assert not strategy.filters(thresholds)
    for k, threshold in thresholds.items():
        for v in [None, threshold + (1 if k == "spread_bps" else -1)]:
            assert strategy.filters({**thresholds, k: v})


def test_token_classes_are_mutually_exclusive():
    rates = {"input": "2", "cached": "1", "output": "8"}
    usage = {"prompt_tokens": 1000, "completion_tokens": 250}
    assert analyst.charge(usage, rates) == D("0.004")
    for cached in range(0, 1001, 100):
        usage["prompt_tokens_details"] = {"cached_tokens": cached}
        assert analyst.charge(usage, rates) == D("0.004") - D(cached) / 1000000
    for invalid in (-1, 1001, True, 0.5):
        usage["prompt_tokens_details"] = {"cached_tokens": invalid}
        with pytest.raises(ValueError):
            analyst.charge(usage, rates)


def test_opinion_contract_is_bound_to_id_expiry_book_and_available_evidence():
    expires = (datetime.now(UTC) + timedelta(seconds=30)).isoformat()
    candidate = {"id": str(uuid4()), "expires_at": expires}
    fields = {
        "candidate_id": candidate["id"],
        "verdict": "PASS",
        "evidence_ids": ["spread_bps"],
        "reason_code": "liquidity",
        "rationale": "Wide spread",
        "invalidation": "Spread narrows",
        "expires_at": expires,
        "target": "standard",
    }
    evidence = {"spread_bps"}
    assert analyst.validate(json.dumps(fields), candidate, evidence, "C") == fields
    for key, value in (
        ("candidate_id", str(uuid4())),
        ("verdict", "BUY"),
        ("target", "tight"),
        ("evidence_ids", ["unknown"]),
        ("quantity", 12),
        ("expires_at", ""),
    ):
        with pytest.raises(ValueError):
            analyst.validate(json.dumps({**fields, key: value}), candidate, evidence, "C")
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    with pytest.raises(ValueError):
        analyst.validate(
            json.dumps({**fields, "expires_at": past}),
            {**candidate, "expires_at": past},
            evidence,
            "D",
        )


def test_unknown_sessions_are_not_zero_returns():
    for book in "ABCD":
        _, empty = reports.summary([], defaultdict(list), defaultdict(list), book)
        assert empty["net_aud"] is None and not empty["eligible"]
        assert empty["profit_factor"] is None and empty["hit_pct"] is None
    assert reports.interval([]) == reports.interval([D(0)]) == (None, None)
    assert reports.interval([D(2)] * 60) == (120, 120)
    assert reports.compare([], "C", "B")["net_aud"] is None


def test_pairing_omits_unavailable_sessions_and_separates_cohorts():
    days = [
        {"cohort": "1", "session": day, "portfolio": book, "net_aud": pnl}
        for day in range(3)
        for book, pnl in [("B", "0"), ("C", None if day == 2 else "1")]
    ]
    result = reports.compare(days, "C", "B")
    assert result["sessions"] == 2 and result["net_aud"] == "2"
    assert result["low_aud"] == result["high_aud"] == "2"
    days[-1]["cohort"] = "2"
    assert reports.compare(days, "C", "B")["net_aud"] is None
