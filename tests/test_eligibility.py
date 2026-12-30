import json
from datetime import UTC, date, datetime, timedelta

import pytest

from trader import config, eligibility, feed_stream, history, qualification
from trader.storage import HistoryError

DAY = date(2026, 12, 30)
NOW = datetime(2026, 12, 30, 14, 25, tzinfo=UTC)


def test_premarket_volume_is_independent_of_price_and_clears_on_disconnect():
    book = feed_stream.Book("ABC", "1", 1)
    packet = {"symbol": "ABC", "conid": "1", "mode": 1, "at": NOW}
    book.update(dict(packet, volume=123), NOW, None)
    later = NOW + timedelta(seconds=6)
    book.update(dict(packet, at=later, last=10), later, None)
    assert book.quote()["volume_at"] == NOW.isoformat()
    book.update(dict(packet, at=later, mode=3), later, None)
    book.update(dict(packet, at=later, last=10), later, None)
    assert book.quote()["volume_at"] is None


def test_regular_session_history_keeps_gaps_half_days_and_missing_partitions(monkeypatch, store):
    days = history._sessions(date(2026, 11, 1), DAY - timedelta(days=1))[-20:]
    calls = []

    def reference(bucket, symbol, session):
        calls.append(session.isoformat())
        assert bucket is store and symbol == "ABC"
        if session.isoformat() not in days[-6:]:
            raise FileNotFoundError
        start, end = qualification.window(session)
        return "digest", [
            {"at": start + i * eligibility.MINUTE, "volume": 1}
            for i in range((end - start) // eligibility.MINUTE)
            if not (session.isoformat() == days[-1] and i == 32)
        ]

    monkeypatch.setattr(qualification, "reference", reference)
    result = eligibility.histories(store, ["ABC"], DAY)["ABC"]
    assert calls == days
    assert result["complete_sessions"] == 5
    assert result["samples_at_first_entry"] == 6
    assert result["minimum_samples"] == 4  # Dec 24 is a half day
    assert result["first_insufficient_minutes"] == 215
    assert result["exceptions"][days[0]] == "missing"
    assert "10:02 ET" in result["exceptions"][days[-1]]
    assert "2026-12-24" not in result["exceptions"]


def test_unverified_reference_blocks_whole_scanner_baseline(monkeypatch, store):
    def reference(bucket, symbol, session):
        if session.day == 29:
            raise HistoryError("private")
        start, _ = qualification.window(session)
        return "digest", [{"at": start + i * eligibility.MINUTE, "volume": 1} for i in range(20)]

    monkeypatch.setattr(qualification, "reference", reference)
    result = eligibility.histories(store, ["ABC"], DAY)["ABC"]
    assert result["samples_at_first_entry"] == 0
    assert result["exceptions"]["2026-12-29"] == "unverified"


@pytest.fixture
def inputs(monkeypatch):
    monkeypatch.setattr(config, "FORWARD", True)
    monkeypatch.setenv("SECTORS", "SPY:Benchmark,ABC:Tech,DEF:Tech")
    plan = {
        "contracts": {"SPY": "1", "ABC": "2", "DEF": "3", "XYZ": "4"},
        "benchmark": "SPY",
        "units_confirmed": True,
        "multiplier": 1,
        "account": "private",
    }
    current = {
        "worker_online": True,
        "broker_status": "connected",
        "fx": "1.6",
        "broker": {
            "synced_at": NOW.isoformat(),
            "currency": "AUD",
            "cash": [],
            "usd_aud": "1.6",
            "fx_source": "ibkr-audusd-midpoint-simulation",
        },
    }
    raw = {}
    coverage = {}
    for symbol, conid in plan["contracts"].items():
        raw[symbol] = {
            "symbol": symbol,
            "conid": conid,
            "at": NOW.isoformat(),
            "realtime": True,
            "fresh": True,
            "volume_at": NOW.isoformat(),
            "bid": "91.01",
            "ask": "91.02",
            "last": "91.01",
        }
        coverage[symbol] = {
            "complete_sessions": 20,
            "samples_at_first_entry": 20,
            "minimum_samples": 19,
        }
    market = {
        "status": "streaming",
        "mapping": history._hash(history._json(plan)),
        "symbols": list(raw.values()),
    }
    return {
        "session": DAY,
        "current": current,
        "plan": plan,
        "market": market,
        "raw": raw,
        "pending": [],
        "coverage": coverage,
        "now": NOW,
    }


def test_symbol_roles_and_simulation_midpoint_without_account_or_price_leak(inputs):
    result = eligibility.inspect(**inputs)
    assert result["ready"] and result["eligible_count"] == 2 and result["pre_open"]
    assert result["fx"]["fresh"] and result["fx"]["simulation_midpoint"]
    assert result["symbols"]["SPY"]["role"] == "benchmark"
    assert result["symbols"]["XYZ"]["role"] == "observation"
    assert result["symbols"]["ABC"]["peers"] == ["DEF"]
    for value in ("private", "91.01", "91.02", "1.6"):
        assert value not in json.dumps(result)


@pytest.mark.parametrize(
    "bad",
    [
        {"bid": None},
        {"last": None},
        {"realtime": False},
        {"volume_at": None},
        {"conid": "999"},
        {"at": (NOW - timedelta(seconds=3)).isoformat()},
    ],
)
def test_missing_peer_data_and_subsequent_reconnect(inputs, bad):
    peer = inputs["raw"]["DEF"]
    before = peer.copy()
    peer.update(bad)
    result = eligibility.inspect(**inputs)
    assert not result["ready"] and result["eligible_count"] == 0
    assert result["symbols"]["ABC"]["context_issues"] == ["No available sector peer"]
    peer.update(before)
    assert eligibility.inspect(**inputs)["ready"]


def test_pending_contract_does_not_hide_other_symbols(inputs):
    inputs["pending"] = ["NEW"]
    inputs["coverage"]["ABC"].update(complete_sessions=4, samples_at_first_entry=4)
    result = eligibility.inspect(**inputs)
    assert not result["ready"] and result["eligible_count"] == 1
    assert result["symbols"]["NEW"]["reason"] == "Unresolved contract"
    assert result["symbols"]["DEF"]["eligible"]


def test_mapping_mismatch_and_stale_fx_never_ready(inputs):
    inputs["market"]["mapping"] = "stale"
    inputs["current"]["broker"]["synced_at"] = (NOW - timedelta(seconds=36)).isoformat()
    result = eligibility.inspect(**inputs)
    assert not result["fx"]["fresh"]
    assert result["issues"] == [
        "Active feed mapping differs from worker configuration",
        "Missing, stale or inconsistent AUD per USD",
    ]
    assert not result["ready"] and result["eligible_count"] == 0


def test_live_profile_stops_before_storage(monkeypatch):
    monkeypatch.setattr(config, "LIVE", True)
    assert not eligibility.check(DAY)["ready"]


def test_command_reads_history_between_two_read_only_snapshots(inputs, store, monkeypatch, capsys):
    from unittest.mock import MagicMock

    first, second = MagicMock(), MagicMock()
    connections = iter([first, second])
    monkeypatch.setattr(eligibility.db, "connect", lambda: next(connections))
    monkeypatch.setattr(eligibility.watchlist, "active", lambda _: inputs["plan"]["contracts"])

    def read_history(_, symbols, session):
        assert first.__enter__.return_value.read_only
        first.__exit__.assert_called_once()
        second.__enter__.assert_not_called()
        assert session == DAY and set(symbols) == set(inputs["coverage"])
        return inputs["coverage"]

    monkeypatch.setattr(eligibility, "histories", read_history)
    conn = second.__enter__.return_value
    conn.execute.return_value.fetchone.return_value = {"quotes": inputs["raw"]}
    monkeypatch.setattr(
        eligibility.db, "control", lambda _: {**inputs["current"], "profile": "paper"}
    )
    monkeypatch.setattr(eligibility.feed, "_plan", lambda *_: inputs["plan"])
    monkeypatch.setattr(eligibility.feed, "snapshot", lambda _: inputs["market"])
    monkeypatch.setattr(
        eligibility, "datetime", MagicMock(now=lambda _: NOW, fromisoformat=datetime.fromisoformat)
    )
    monkeypatch.setattr("sys.argv", ["eligibility", DAY.isoformat()])
    assert eligibility.main() == 0
    assert json.loads(capsys.readouterr().out)["eligible_count"] == 2
    assert "READ ONLY" in conn.execute.call_args_list[0].args[0]
