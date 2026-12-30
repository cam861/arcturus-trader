"""Forward-only checks. No market, model or broker I/O."""

import csv
import io
from collections import defaultdict
from decimal import Decimal as D
from importlib import util

import pytest

from trader import config, reports, risk, strategy


@pytest.mark.parametrize("sector", [None, D(0), D(2)])
def test_missing_or_flat_peer_does_not_break_entire_scan(sector):
    row = {"volume": 2, "vwap": "10", "high": "10", "close": "10"}
    data = strategy.features(
        "TST", [row], {"ask": "10", "bid": "9.99"}, {"volume": 2, "samples": 6}, D(1), sector
    )
    assert D(data["score"]) == (D("90.2") if sector else D(90))
    assert bool(strategy.filters(data)) == (sector is None)


@pytest.mark.parametrize("profile,execution", [("live", "disabled"), ("paper", "enabled")])
def test_simulator_cannot_be_used_for_routing(monkeypatch, profile, execution):
    monkeypatch.setenv("FORWARD_SIMULATION", "enabled")
    monkeypatch.setenv("PROFILE", profile)
    monkeypatch.setenv("PAPER_EXECUTION", execution)
    spec = util.spec_from_file_location("trial_config", config.__file__)
    with pytest.raises(RuntimeError, match="Forward simulation"):
        spec.loader.exec_module(util.module_from_spec(spec))


def test_virtual_compounding_keeps_broker_cap():
    def plan(equity, forward):
        opening = D(equity) if forward else min(D(equity), risk.ALLOCATION)
        cap = risk.Capacity(D(equity), D(equity), opening, opening)
        return risk.size(cap, D(100), D(99), D("1.5"), forward=forward)

    assert [plan(e, True)["quantity"] for e in (4000, 5000, 6000)] == [4, 5, 7]
    assert plan(6000, False)["quantity"] == 5
    with pytest.raises(risk.PaperError):
        plan(1500, False)
    minimum = plan(1500, True)
    assert minimum["floor_override"] and minimum["quantity"] == 1
    assert minimum["risk_aud"] == "4.65"


@pytest.mark.parametrize(
    "used",
    [
        {"risk": 11},
        {"day_loss": 11},
        {"week_loss": 41},
        {"sector": 550},
        {"count": 3},
        {"gross": 1400},
    ],
)
def test_simulated_minimum_never_overrides_portfolio(used):
    cap = risk.Capacity(*[D(1500)] * 4, **used)
    with pytest.raises(risk.PaperError):
        risk.size(cap, D(100), D(99), D("1.5"), forward=True)


@pytest.mark.parametrize(
    "opinion,expected", [("PASS", "PASS"), ("ACCEPT", "ACCEPT"), (None, "No decision")]
)
def test_journal_never_books_skipped_trades(opinion, expected):
    common = {
        "at": "time",
        "session": "2026-12-29",
        "symbol": "TST",
        "model": "model",
        "latency_ms": 23,
        "cost_usd": None,
    }
    b = dict(common, id="b", portfolio="B", verdict="accepted")
    c = dict(
        common,
        id="c",
        portfolio="C",
        verdict="blocked",
        reason="Operational issue",
        analyst={
            "evidence": {"verdict": opinion, "rationale": "=test"} if opinion else {},
            "reason": "Analyst unresolved",
        },
    )
    base = {"status": "closed", "net_aud": D("1.23"), "quantity": 1, "risk_aud": D("4.65")}
    entries = [
        dict(base, decision="b", hypothetical=False),
        dict(base, decision="c", hypothetical=opinion != "ACCEPT", floor_override=True),
    ]
    (review,) = reports.forward_reviews([b, c], entries)
    assert review["opinion"] == expected and review["b_net_aud"] == "1.23"
    assert review["c_net_aud"] == ("1.23" if opinion == "ACCEPT" else None)
    assert review["c_what_if_aud"] == ("1.23" if opinion == "PASS" else None)
    assert review["c_floor_override"] == (True if opinion == "ACCEPT" else None)
    assert (
        reports.forward_reviews([dict(b, session="2026-12-28"), c], entries)[0]["b_status"]
        == "Missing"
    )
    c["analyst"] = {"evidence": {"requested": False}}
    assert reports.forward_reviews([b, c], entries)[0]["opinion"] == "Not asked"
    if opinion:
        data = {
            "version": "v",
            "profile": "paper",
            "account": None,
            "start": "",
            "end": "",
            "as_of": "",
            "reviews": [review],
        }
        (row,) = csv.DictReader(io.StringIO(reports.export(data, "reviews")))
        assert row["reason"] == "'=test"


def test_inactive_books_not_reported_as_flat_days():
    day = {
        "session": "2026-12-29",
        "mapping": "m",
        "strategy": "s",
        "model": "x",
        "complete": True,
        "settings": {"ai": True, "forward": "BC-v1"},
    }
    for book in "AD":
        daily, stats = reports.summary([day], defaultdict(list), defaultdict(list), book)
        assert not daily and stats["sessions"] == 0 and stats["net_aud"] is None
