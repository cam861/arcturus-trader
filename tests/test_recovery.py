import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from trader import config, feed_stream, forward_replay, qualification, recovery, strategy

START = datetime(2026, 12, 29, 14, 30, tzinfo=UTC)
MIN = timedelta(minutes=1)
END = START + 390 * MIN


@pytest.fixture(autouse=True)
def enable(monkeypatch):
    monkeypatch.setattr(config, "FORWARD", True)
    monkeypatch.setenv("FORWARD_RECOVERY", "enabled")
    monkeypatch.setenv("SECTORS", "SPY:Benchmark,ANT:Software,MSFT:Software")


def test_correction_resets_baseline_and_stale_last_does_not_mark():
    b = feed_stream.Book("SPY", "1", 1)
    for n, v in [(0, 100), (1, 98), (2, 105), (7, 120)]:
        t = START + timedelta(seconds=n)
        b.update(
            {
                "symbol": "SPY",
                "conid": "1",
                "mode": 1,
                "at": t,
                "volume": v,
                **({"last": 10, "bid": 9, "ask": 11} if not n else {}),
            },
            t,
            (START, END),
        )
    assert not b.current.complete
    assert b.current.volume == 7 and b.current.observed == 22
    assert b.current.faults.issuperset({"volume_correction", "stale_last"})
    assert not strategy.valid_quote({**b.quote(), "fresh": True}, t)


def test_volume_without_recent_last_preserves_events_but_cannot_create_a_bar():
    from queue import Queue

    from trader import feed

    book = feed_stream.Book("IBM", "1", 1)
    minute = START + 5 * MIN
    # A last price nine seconds before the minute and two later volume changes.
    for offset, fields in [
        (-9, {"last": 10, "volume": 100}),
        (0, {"bid": 9, "ask": 11}),
        (12, {"volume": 110}),
        (42, {"volume": 120}),
    ]:
        t = minute + timedelta(seconds=offset)
        book.update({"symbol": "IBM", "conid": "1", "at": t, "mode": 1, **fields}, t, (START, END))
    symbol, bar = book.close()
    assert bar.observed == 20 and bar.volume == 0 and bar.open is None
    assert "stale_last" in bar.faults and not bar.complete
    conn, queue = MagicMock(), Queue()
    feed._persist(conn, "frozen", 1, queue, [(symbol, bar)])
    conn.execute.assert_not_called()
    assert queue.get_nowait() == ("frozen", minute, [("IBM", bar)])


def test_merge_prefers_original_and_cannot_change_raw(monkeypatch):
    rows = [{"at": START, "complete": False}, {"at": START + MIN, "complete": True}]
    before = [r.copy() for r in rows]
    fixes = [{"at": START + i * MIN, "complete": True, "source": "TRADES"} for i in range(3)]
    ans = recovery.combine(rows, fixes)
    assert ans == [fixes[0], rows[1], fixes[2]] and rows == before
    assert strategy.continuous(ans, START) and not strategy.continuous(rows, START)
    monkeypatch.setattr(config, "FORWARD", False)
    assert recovery.overlay(None, None, rows, START, END) is rows


@pytest.mark.parametrize(
    "bad",
    [
        {"date": END},
        {"date": START + timedelta(seconds=1)},
        {"date": START.replace(tzinfo=None)},
        {"high": 1},
        {"average": float("nan")},
        {"volume": 0},
    ],
)
def test_checked_rejects_invalid_or_unfinished_bars(bad):
    item = {"date": START, "open": 3, "high": 4, "low": 2, "close": 4, "average": 3, "volume": 8}
    assert recovery.checked(SimpleNamespace(**item), START, END)["volume"] == 8
    assert recovery.checked(SimpleNamespace(**{**item, **bad}), START, END) is None


@pytest.mark.parametrize(("observed", "factor"), [(100, 1), (10000, 100), (1000, None)])
def test_units_require_independent_volume_samples(observed, factor):
    raw = [
        {"at": START + i * MIN, "observed": D(observed), "complete": False, "fault": "stale_last"}
        for i in range(6)
    ]
    bars = {r["at"]: {"volume": D(100)} for r in raw}
    assert recovery.units(raw, bars) == factor
    assert recovery.units(raw[:4], bars) is None


def test_scanner_detects_market_peer_fx_and_quote_loss():
    rows = {s: [{"at": START, "complete": True}] for s in ("SPY", "MSFT", "ANT")}
    quotes = {
        "ANT": {
            "fresh": True,
            "realtime": True,
            "bid": "10",
            "ask": "11",
            "conid": "1",
            "at": (START + MIN).isoformat(),
        }
    }

    def state(fx=True):
        return recovery.coverage(rows, START, 1, "SPY", fx, START + MIN, END, quotes)

    assert state()["level"] == "ready"
    assert state(False)["level"] == "unavailable"
    rows["SPY"][0]["complete"] = False
    assert "SPY gap" in state()["message"]
    rows["SPY"][0]["complete"] = True
    rows["MSFT"][0]["complete"] = False
    assert state()["level"] == "unavailable" and "peer gap" in state()["message"]
    rows["MSFT"][0]["complete"] = True
    quotes.clear()
    assert state()["level"] == "unavailable"


def test_history_uses_same_verified_contract(monkeypatch):
    c = SimpleNamespace(symbol="ANT", conId=123, secType="STK")
    ib = SimpleNamespace(reqHistoricalDataAsync=AsyncMock(return_value=[1]))
    s = SimpleNamespace(tickers={"123": SimpleNamespace(contract=c)}, ib=ib, ready=True, revision=1)
    monkeypatch.setattr(recovery.gateway, "session", s)
    assert not asyncio.run(recovery.history(s, 2, "ANT", "123"))
    assert not asyncio.run(recovery.history(s, 1, "ABC", "123"))
    assert asyncio.run(recovery.history(s, 1, "ANT", "123")) == [1]
    kw = ib.reqHistoricalDataAsync.call_args.kwargs
    assert kw["useRTH"] and kw["whatToShow"] == "TRADES" and kw["barSizeSetting"] == "1 min"


def test_qualification_days_and_alert_edges():
    assert len(qualification.cohort((START + 24 * 60 * MIN).date())) == 20
    conn = MagicMock()
    state = {"level": "unavailable", "message": "benchmark gap"}
    recovery.status(conn, {}, state)
    recovery.status(conn, {"eligibility": state}, state)
    assert conn.execute.call_count == 2


def scenario(volume, delay=5):
    rows = {
        s: [
            {
                "at": START + i * MIN,
                "open": D(10),
                "close": D(11 if i == 19 and s == "ANT" else 10),
                "high": D("10.20"),
                "low": D(9),
                "volume": D(10),
                "vwap": D(10),
                "complete": True,
            }
            for i in range(20)
        ]
        for s in ["ANT", "MSFT", "SPY"]
    }
    end = START + 20 * MIN
    tape = {
        "ANT": [
            (end + timedelta(seconds=i), end + timedelta(seconds=i), bid, ask, "1")
            for i, bid, ask in [
                (4, "10.99", "11.00"),
                (delay, "11.00", "11.01"),
                (delay + 1, "8.95", "9.02"),
            ]
        ]
    }
    return forward_replay.replay(
        rows,
        tape,
        START,
        end + MIN,
        END,
        lambda _s, _n: {"volume": volume, "samples": 20},
        lambda _: D("1.5"),
    )


def test_replay_no_future_quote_no_ai_bypass():
    assert not scenario(400)["ai_queue"]
    result = scenario(150, 46)
    assert result["ai_queue"] == ["ANT"] and not result["book_b"]
    row = scenario(150)["signals"][0]
    assert row["status"] == "closed" and row["entry"] == D("11.01")
    assert row["exit"] == D("8.95") and row["net_aud"] < 0
    assert row["now"] < row["entry_at"] < row["exit_at"]


def test_production_scan_waits_for_repaired_spy_then_queues_b_and_c(monkeypatch):
    from trader import engine

    end = START + 20 * MIN
    now = end + timedelta(seconds=9)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(engine, "datetime", Clock)
    monkeypatch.setattr(strategy, "datetime", Clock)
    monkeypatch.setattr(engine.paper, "snapshot", lambda _: {"running": False})
    monkeypatch.setattr(engine.paper, "preview", lambda *_: {"quantity": 1})
    monkeypatch.setattr(engine, "_prior", lambda *_: {"volume": D(150), "samples": 20})
    rows = {
        s: [
            {
                "at": START + i * MIN,
                "open": D(10),
                "close": D(11 if i == 19 and s == "ANT" else 10),
                "high": D(11) if i == 19 else D("10.20"),
                "low": D(9),
                "volume": D(10),
                "vwap": D(10),
                "complete": i < 20 and not (s == "SPY" and i == 0),
            }
            for i in range(21)
        ]
        for s in ["ANT", "MSFT", "SPY"]
    }
    monkeypatch.setattr(engine.feed, "bars", lambda _, s, *args: rows[s])
    symbol_rows = [
        {
            "symbol": s,
            "fresh": True,
            "realtime": True,
            "conid": str(i + 1),
            "at": now.isoformat(),
            "ask": "11.00",
            "bid": "10.99",
        }
        for i, s in enumerate(rows)
    ]
    market = {"mapping": "frozen", "symbols": symbol_rows}
    conn = MagicMock()
    repaired = []

    def execute(sql, *_):
        if "FROM forward_repairs" in sql:
            return repaired
        result = MagicMock()
        result.fetchone.return_value = {"positions": 0, "risk": 0}
        result.rowcount = 1
        return result

    conn.execute.side_effect = execute
    state = {"broker": {"synced_at": now.isoformat()}, "fx": "1.5"}
    assert not engine.scan(conn, market, state, START.date(), (START, END))
    repaired.append(
        {**rows["SPY"][0], "symbol": "SPY", "complete": True, "digest": "abc", "source": "TRADES"}
    )
    batch = engine.scan(conn, market, state, START.date(), (START, END))
    assert [s["portfolio"] for s in batch] == ["B", "C"]
    assert batch[0]["evidence"]["repairs"] == {"SPY": ["abc"]}
    assert not batch[0]["blocked"] and not strategy.filters(batch[0]["evidence"])
    now = end + timedelta(seconds=46)
    batch = engine.scan(conn, market, state, START.date(), (START, END))
    assert batch[0]["blocked"] == "Signal expired"


def test_original_complete_and_wrong_mapping_cannot_be_used_as_repairs():
    conn = MagicMock()
    raw = [{"at": START + i * MIN, "volume": D(10), "complete": True} for i in range(5)]
    bars = {r["at"]: r for r in raw}
    gap = START + 5 * MIN
    bars[gap] = {
        "open": D(5),
        "high": D(6),
        "low": D(4),
        "close": D(5),
        "vwap": D(5),
        "volume": D(10),
    }
    recovery.persist(conn, "frozen", "ANT", raw, bars, {gap})
    sql, values = conn.execute.call_args.args
    assert "INSERT INTO forward_repairs" in sql and "ON CONFLICT DO NOTHING" in sql
    assert values[:3] == ("frozen", "ANT", gap)
    assert len(values) == sql.count("%s")


def test_overlay_respects_verified_source_receipt_and_journal_warning():
    import os

    import psycopg
    from psycopg.rows import dict_row

    from trader import db, feed

    dsn = os.getenv("WATCHLIST_TEST_DSN")
    if not dsn:
        pytest.skip("Set WATCHLIST_TEST_DSN for PostgreSQL recovery checks")
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        conn.execute("SET search_path TO pg_temp")
        for ddl in (db.SCHEMA, feed.SCHEMA, recovery.SCHEMA):
            conn.execute(ddl)
        conn.execute("INSERT INTO control(profile) VALUES('paper')")
        conn.execute("INSERT INTO feed_plans(mapping, definition) VALUES ('frozen','{}')")
        boundary = START + 20 * MIN
        for symbol, source, factor, received in (
            ("IBM", recovery.VERSION, 1, boundary),
            ("MSFT", "Massive", 1, boundary),
            ("SPY", recovery.VERSION, 10, boundary),
            ("ANT", recovery.VERSION, 1, boundary + timedelta(seconds=46)),
        ):
            conn.execute(
                """INSERT INTO forward_repairs(mapping,symbol,at,source,reason,digest,factor,
                op,hi,lo,cl,volume,vwap,received_at)
                VALUES('frozen',%s,%s,%s,'missing','test',%s,1,1,1,1,1,1,%s)""",
                (symbol, START + 5 * MIN, source, factor, received),
            )
        raw = {s: [] for s in ("IBM", "MSFT", "SPY", "ANT")}
        merged = recovery.overlay(conn, "frozen", raw, START, boundary + timedelta(seconds=45))
        assert [s for s in merged if merged[s]] == ["IBM"]
        assert merged["IBM"][0]["received_at"] == boundary
        assert not any(raw.values()) and not feed.bars(conn, "IBM", START.date(), "frozen")
        assert not any(recovery.overlay(conn, "other", raw, START, END).values())
        banner = recovery.coverage(raw, START, 20, "SPY", True, boundary, END, {})
        for _ in range(2):
            recovery.status(conn, db.control(conn), banner)
        assert conn.execute("SELECT action,detail FROM events").fetchall() == [
            {"action": "scanner.unavailable", "detail": banner["message"]}
        ]


@pytest.fixture
def ibm_gap(monkeypatch):
    monkeypatch.setenv("SECTORS", "SPY:Benchmark,IBM:Tech,AAPL:Tech,GM:Auto,F:Auto")
    rows = {
        s: [
            {
                "at": START + i * MIN,
                "complete": True,
                "open": D(10),
                "close": D(11 if i == 19 and s in ("IBM", "AAPL", "GM") else 10),
                "high": D(11 if i == 19 else 10),
                "low": D(9),
                "volume": D(10),
                "vwap": D(10),
            }
            for i in range(20)
        ]
        for s in ("SPY", "IBM", "AAPL", "GM", "F")
    }
    del rows["IBM"][5]
    return rows


def test_missing_peer_only_blocks_its_sector_and_flat_peer_is_valid(ibm_gap):
    now = START + 20 * MIN + timedelta(seconds=4)
    rows = ibm_gap
    tape = {s: [(now, now, "10.99", "11", "1")] for s in ("GM", "AAPL")}
    signals, gaps = forward_replay.candidates(
        rows, tape, START, now, END, lambda *_: {"samples": 20, "volume": 150}, lambda _: D("1.5")
    )
    assert gaps == {"IBM": 5}
    assert [s["symbol"] for s in signals if s["ai_eligible"]] == ["GM"]
    assert next(s for s in signals if s["symbol"] == "AAPL")["blockers"] == [
        "Missing sector bps",
        "No usable sector peer · IBM (Missing or incomplete 09:35 ET bar)",
    ]
    quote = {
        "at": now.isoformat(),
        "bid": "10.99",
        "ask": "11",
        "realtime": True,
        "fresh": True,
        "conid": "1",
    }
    banner = recovery.coverage(rows, START, 20, "SPY", True, now, END, {"GM": quote})
    assert banner["level"] == "degraded" and "peer gap (1)" in banner["message"]


def test_live_scanner_identifies_opening_gap_without_consuming_peer(monkeypatch, ibm_gap):
    from trader import engine

    now = START + 20 * MIN + timedelta(seconds=4)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(engine, "datetime", Clock)
    monkeypatch.setattr(strategy, "datetime", Clock)
    monkeypatch.setattr(engine.feed, "bars", lambda _, s, *_args: ibm_gap[s])
    monkeypatch.setattr(engine.paper, "snapshot", lambda _: {"running": False})
    monkeypatch.setattr(engine.paper, "preview", lambda *_: {"quantity": 1})
    monkeypatch.setattr(engine, "_prior", lambda *_: {"volume": D(150), "samples": 20})
    quote = {"fresh": True, "realtime": True, "at": now.isoformat(), "bid": "10.99", "ask": "11"}
    market = {
        "mapping": "frozen",
        "symbols": [
            {**quote, "symbol": s, "conid": str(i)} for i, s in enumerate(reversed(ibm_gap), 1)
        ],
    }
    conn = MagicMock()
    conn.execute.return_value.rowcount = 1
    conn.execute.return_value.fetchone.return_value = {"positions": 0, "risk": 0}
    state = {"broker": {"synced_at": now.isoformat()}, "fx": "1.5"}
    batch = engine.scan(conn, market, state, START.date(), (START, END))
    assert [(s["candidate"]["symbol"], s["portfolio"]) for s in batch] == [("GM", "B"), ("GM", "C")]
    board = {r["symbol"]: r for r in conn.execute.call_args.args[1][0].obj}
    for symbol in ("IBM", "AAPL"):
        assert "09:35 ET" in board[symbol]["reason"]
        assert not board[symbol].get("quantity")
    assert "IBM" in board["AAPL"]["reason"] and "peer" in board["AAPL"]["reason"]
    assert board["GM"]["status"] == "breakout"
    assert len(ibm_gap["IBM"]) == 19
