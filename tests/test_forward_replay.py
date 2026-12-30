"""Exercise replay with in-memory Parquet recordings and a read-only journal double."""

from datetime import date, timedelta
from unittest.mock import MagicMock

import pytest

from trader import config, feed, feed_stream, qualification
from trader import forward_replay as replay

DAY = date(2026, 12, 29)
OPEN, CLOSE = qualification.window(DAY)
SECOND = timedelta(seconds=1)
FULL = {"bid": "9.99", "ask": "10.00", "last": "10"}


def event(offset, fields, lag=0):
    when = OPEN + offset * SECOND
    return {
        "at": when.isoformat(),
        "received": (when + lag * SECOND).isoformat(),
        "symbol": "IBM",
        "conid": "1",
        "fields": fields,
        "availability": 1,
    }


def record(*events):
    minute = feed_stream.Minute(OPEN)
    minute.events.extend(events)
    feed._archive("mapping", OPEN, [("IBM", minute)])


def test_same_minute_reconnect_cannot_borrow_prior_sides(store):
    record(event(0, FULL))
    record(event(0.5, {"last": "10"}), event(1, {"ask": "10.1"}), event(1.5, {"bid": "10"}))
    tape, count = replay.archive(DAY, "mapping", {"IBM": "1", "SPY": "2"}, OPEN, CLOSE)
    assert count == 1
    assert replay.quote_at(tape, "IBM", OPEN)
    assert not replay.quote_at(tape, "IBM", OPEN + SECOND)
    assert replay.quote_at(tape, "IBM", OPEN + 1.5 * SECOND)["bid"] == "10"
    assert not replay.quote_at(tape, "SPY", OPEN)


def test_no_executable_quote_over_interruption_or_from_old_delayed_packet(store):
    record(event(0, FULL), event(0.5, FULL, 0.5), event(1.5, {"ask": "10.1"}), event(2, FULL))
    tape, _ = replay.archive(DAY, "mapping", {"IBM": "1"}, OPEN, CLOSE, [OPEN + 0.7 * SECOND])
    assert not replay.quote_at(tape, "IBM", OPEN + 0.8 * SECOND)
    assert not replay.quote_at(tape, "IBM", OPEN + SECOND)
    assert not replay.quote_at(tape, "IBM", OPEN + 1.5 * SECOND)
    assert replay.quote_at(tape, "IBM", OPEN + 2 * SECOND)


def test_receipt_time_gates_quote_and_oldest_side_controls_expiry(store):
    record(event(0, FULL, 1), event(1.25, {"last": "10.02"}))
    tape, _ = replay.archive(DAY, "mapping", {"IBM": "1"}, OPEN, CLOSE)
    assert not replay.quote_at(tape, "IBM", OPEN + 0.5 * SECOND)
    assert replay.quote_at(tape, "IBM", OPEN + SECOND)
    assert not replay.quote_at(tape, "IBM", OPEN + 2.1 * SECOND)


@pytest.mark.parametrize("bad", [event(10, FULL, -0.01), event(60, FULL)])
def test_wrong_minute_or_impossible_receipt_time_rejected(store, bad):
    record(bad)
    with pytest.raises(ValueError, match="timestamp"):
        replay.archive(DAY, "mapping", {"IBM": "1"}, OPEN, CLOSE)


def test_stored_only_distinguishes_raw_coverage_fx_and_missing_inputs(monkeypatch, store):
    record(event(0, FULL))
    monkeypatch.setattr(config, "FORWARD", True)
    sectors = "IBM:Tech,ABC:Tech,SPY:Benchmark"
    monkeypatch.setenv("SECTORS", sectors)
    monkeypatch.setattr(config, "secret", lambda *_: pytest.fail("Provider key requested"))
    monkeypatch.setattr(replay.httpx, "Client", lambda *_a, **_kw: pytest.fail("Network"))
    monkeypatch.setattr(replay.db, "control", lambda _: {"account_digest": "account"})
    raw = [{"at": OPEN, "complete": True}]
    monkeypatch.setattr(feed, "bars", lambda _, s, *_args: raw if s == "IBM" else [])
    conn = MagicMock()
    monkeypatch.setattr(replay.db, "connect", lambda: conn)
    definition = {
        "profile": "paper",
        "store": store.identity,
        "account": "account",
        "contracts": {"IBM": "1", "ABC": "2", "SPY": "3"},
        "sectors": sectors,
        "benchmark": "SPY",
    }

    def execute(sql, *_):
        if sql.startswith("SET TRANSACTION READ ONLY") or "FROM feed_incidents" in sql:
            return []
        if "FROM experiment_days" in sql:
            result = MagicMock()
            result.fetchone.return_value = {"definition": definition, "mapping": "mapping"}
            return result
        assert "FROM observations" in sql
        return [
            {
                "at": OPEN + i * SECOND,
                "snapshot": {
                    "synced_at": (OPEN + (i - age) * SECOND).isoformat(),
                    "currency": "AUD",
                    "cash": [],
                    "usd_aud": rate,
                },
            }
            for i, (age, rate) in enumerate([(0, "1.6"), (36, "1.6"), (0, None)])
        ]

    conn.__enter__.return_value.execute.side_effect = execute

    def reference(_store, s, day):
        assert day == DAY
        if s == "SPY":
            raise FileNotFoundError
        if s == "ABC":
            raise replay.HistoryError("bad checksum")
        return "verified", [{"event_time": OPEN + replay.MIN, "volume": 10, "vwap": 10}]

    monkeypatch.setattr(qualification, "reference", reference)
    result = replay.report(DAY, stored_only=True)
    assert result["recorded_minutes"] == 1 and result["expected_minutes"] == 390
    assert result["fx_seconds_covered"] == 1
    assert result["usable_fx_snapshots"] == 1 and result["fx_snapshots"] == 3
    assert result["reference_issues"] == {"IBM": "partial", "ABC": "unverified", "SPY": "missing"}
    assert result["reference_gaps"]["IBM"][:3] == [0, 2, 3]
    assert result["missing_quote_archives"] == ["ABC", "SPY"]
    assert result["raw_complete_minutes"]["IBM"] == len(raw) == 1
    assert result["replay_complete_minutes"]["IBM"] == 2
    assert result["blocked_from_minute"] == {"IBM": 2, "ABC": 0}
    assert not result["book_b"] and not result["ai_queue"]


def test_fx_cannot_arrive_before_sync_or_survive_an_empty_update():
    future = [(OPEN, OPEN + SECOND, "1.6")]
    assert replay.rate_at(future, OPEN + SECOND) is None
    rates = [(OPEN, OPEN, "1.6"), (OPEN + SECOND, OPEN + SECOND, None)]
    assert replay.rate_at(rates, OPEN)
    assert replay.rate_at(rates, OPEN + SECOND) is None


def test_partial_capture_does_not_classify_a_future_scan(monkeypatch):
    monkeypatch.setenv("SECTORS", "IBM:Tech")
    rows = {"IBM": [{"at": OPEN + n * replay.MIN, "complete": True} for n in range(20)]}
    cutoff = OPEN + 20 * replay.MIN + SECOND
    result = replay.replay(rows, {}, OPEN, cutoff, CLOSE, None, None)
    assert not result["signals"] and not result["ai_queue"]
