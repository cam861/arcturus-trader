"""Watchlist controls and streaming transitions. No external broker requests."""

import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from queue import Queue
from unittest.mock import Mock

import psycopg
import pytest
from psycopg.rows import dict_row

from trader import db, engine, feed, feed_stream, library, paper, watchlist


def test_resolve_only_unique_us_stock_with_matching_usd_contract(monkeypatch):
    gateway = Mock(routes={})
    monkeypatch.setattr(watchlist.broker, "_Gateway", lambda *args: gateway)
    stock = {"assetClass": "STK", "contracts": [{"conid": 1, "isUS": True}]}
    info = {"currency": "USD", "symbol": "TEST"}
    gateway.read.side_effect = [{"TEST": [stock]}, info]
    assert watchlist.resolve("TEST") == "1"
    assert gateway.routes == {
        "stocks": "trsrv/stocks?symbols=TEST",
        "contract": "iserver/contract/1/info",
    }
    for choices, details in [
        ([], info),
        ([stock, stock], info),
        ([dict(stock, assetClass="OPT")], info),
        ([dict(stock, contracts=[{"conid": 1, "isUS": False}])], info),
        ([stock], dict(info, currency="CAD")),
        ([stock], dict(info, symbol="OTHER")),
    ]:
        gateway.read.side_effect = [{"TEST": choices}, details]
        with pytest.raises(ValueError):
            watchlist.resolve("TEST")
    with pytest.raises(ValueError):
        watchlist.resolve("A&symbols=TEST")


def test_subscription_diff_keeps_live_books_flushes_partial_and_cancels_only_sent(store):
    previous = {"contracts": {"A": "1", "B": "2", "C": "3"}, "multiplier": 1}
    empty = {"positions": [], "orders": []}
    books, closed = {}, []
    cancel, pending = feed._subscriptions(books, [], previous, empty, closed)
    assert not cancel and pending == ["A", "B", "C"]
    old = books["1"]
    stamp = datetime(2026, 12, 28, 15, tzinfo=UTC)
    bar = feed_stream.Minute(stamp)
    bar.events.append({"symbol": "B", "price": "42"})
    bar.trade(Decimal(42), Decimal(5))
    bar.last_update = stamp + timedelta(seconds=59)
    books["2"].current = bar
    next_plan = {"contracts": {"A": "1", "D": "4"}, "multiplier": 1}
    cancel, pending = feed._subscriptions(books, ["C"], next_plan, empty, closed)
    assert cancel == ["2"] and pending == ["D"]
    assert feed_stream.unsubscribe(cancel[0]) == "umd+2+{}"
    with pytest.raises(feed.BrokerError):
        feed_stream.unsubscribe("2+{}")
    assert books["1"] is old and set(books) == {"1", "4"}
    assert closed == [("B", bar)] and not bar.complete
    digest = feed._archive("previous", stamp, closed)
    assert feed._recorded(store, "previous", stamp, digest)
    cancel, pending = feed._subscriptions(
        books, pending, {"contracts": {}, "multiplier": 1}, empty, []
    )
    assert cancel == ["1"] and not pending and not books


@pytest.fixture
def database():
    dsn = os.getenv("WATCHLIST_TEST_DSN")
    if not dsn:
        pytest.skip("Set WATCHLIST_TEST_DSN for PostgreSQL watchlist integration checks")
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        # All tables are session-local, even when the server has existing application tables.
        conn.execute("SET search_path TO pg_temp")
        for ddl in (
            db.SCHEMA,
            library.SCHEMA,
            engine.SCHEMA,
            paper.SCHEMA,
            watchlist.SCHEMA,
            feed.SCHEMA,
        ):
            conn.execute(ddl)
        conn.execute("INSERT INTO control(profile) VALUES('paper')")
        yield conn


def test_watchlist_persistence_and_compatible_chart_history(database, store, monkeypatch):
    conn = database
    monkeypatch.delenv("FEED_START", raising=False)
    seed = {"TSLA": "123", "IBM": "456"}
    watchlist.seed(conn, seed)
    assert watchlist.active(conn) == seed
    original = feed._plan(conn, db.control(conn))
    mapping = feed._freeze(conn, original)
    feed._state(conn, mapping, 1, "waiting", "test")
    stamp = datetime(2026, 12, 28, 15, tzinfo=UTC)
    session = date(2026, 12, 28)

    def save(revision, minute):
        bar = feed_stream.Minute(stamp + timedelta(minutes=minute))
        bar.trade(Decimal(42), Decimal(3))
        feed._persist(conn, revision, 1, Queue(), [("TSLA", bar)])

    save(mapping, 0)
    for i, change in enumerate(
        [
            {"account": "another"},
            {"contracts": {"TSLA": "999"}},
            {"multiplier": 500},
            {"store": "other"},
        ]
    ):
        save(feed._freeze(conn, {**original, **change}), i + 1)
    watchlist.edit(conn, "TSLA", True)
    watchlist.seed(conn, seed)
    assert watchlist.active(conn) == {"IBM": "456"}
    archived = feed._freeze(conn, feed._plan(conn, db.control(conn)))
    feed._state(conn, archived, 1, "waiting", "test")
    assert len(feed.chart_bars(conn, "TSLA", "123", session)) == 1
    assert not feed.bars(conn, "TSLA", session, archived)
    watchlist.edit(conn, "TSLA", False)
    restored = feed._freeze(conn, feed._plan(conn, db.control(conn)))
    assert restored != mapping
    feed._state(conn, restored, 1, "streaming", "test")
    save(restored, 6)
    assert len(feed.bars(conn, "TSLA", session, restored)) == 1
    assert [r["at"] for r in feed.chart_bars(conn, "TSLA", "123", session)] == [
        stamp,
        stamp + timedelta(minutes=6),
    ]
    state = conn.execute("SELECT * FROM feed_state JOIN feed_plans USING(mapping)").fetchone()
    assert len(feed._display(conn, state, stamp + timedelta(minutes=7))) == 2
    with pytest.raises(ValueError, match="already"):
        watchlist.edit(conn, "IBM", False)
    watchlist.edit(conn, "NEW", False)
    assert watchlist.listing(conn)[-1]["conid"] is None
    watchlist.edit(conn, "NEW", True)
    assert len(watchlist.listing(conn)) == 2
    monkeypatch.setattr(watchlist, "LIMIT", 2)
    with pytest.raises(ValueError, match="limit"):
        watchlist.edit(conn, "NEW", False)
    monkeypatch.setattr(paper, "can_disconnect", lambda c: False)
    with pytest.raises(ValueError, match="exposure"):
        watchlist.edit(conn, "TSLA", True)


def test_live_edit_lifecycle_on_one_socket(database, store, monkeypatch):
    """Exercise the subscription loop against isolated PostgreSQL and an in-memory wire."""
    conn = database
    monkeypatch.delenv("FEED_START", raising=False)
    watchlist.seed(conn, {"A": "1"})
    conn.execute("""UPDATE control SET broker_status='connected',heartbeat=now(),
         broker=jsonb_build_object('synced_at',now(),'positions','[]'::jsonb,'orders','[]'::jsonb)""")
    state = db.control(conn)
    plan = feed._plan(conn, state)
    mapping = feed._freeze(conn, plan)
    conn.commit()
    conn.autocommit = True
    lookup = Mock(return_value="2")
    monkeypatch.setattr(watchlist, "resolve", lookup)
    sent = []
    steps = iter([("B", False), ("B", True), ("B", False), ("A", True), ("B", True)])

    class Stream:
        def send(self, frame):
            sent.append(frame)

        def recv(self, timeout):
            symbol, archive = next(steps)
            with conn.transaction():
                db.control(conn, lock=True)
                watchlist.edit(conn, symbol, archive)
            watchlist.resolve_next(conn)
            raise TimeoutError

    from contextlib import nullcontext

    monkeypatch.setattr(feed_stream, "stream", lambda *args: nullcontext(Stream()))
    monkeypatch.setattr(feed, "time", Mock(monotonic=Mock(side_effect=range(100))))
    feed._listen(conn, mapping, plan, state, Queue())
    lookup.assert_called_once_with("B")
    assert sent == [
        feed_stream.subscribe("1"),
        feed_stream.subscribe("2"),
        "umd+2+{}",
        feed_stream.subscribe("2"),
        "umd+1+{}",
        "umd+2+{}",
    ]
    assert not watchlist.active(conn)
    assert all(row["archived"] for row in watchlist.listing(conn))


def test_lookup_waits_for_login_retries_and_rejects_cancelled_results(database, monkeypatch):
    conn = database
    lookup = Mock(side_effect=[TimeoutError("secret"), "22"])
    monkeypatch.setattr(watchlist, "resolve", lookup)
    watchlist.edit(conn, "B", False)
    watchlist.resolve_next(conn)
    lookup.assert_not_called()
    conn.execute("UPDATE control SET broker_status='connected'")
    watchlist.resolve_next(conn)
    failure = watchlist.listing(conn)[0]["error"]
    assert failure and "secret" not in failure
    watchlist.edit(conn, "B", False)
    watchlist.resolve_next(conn)
    assert watchlist.active(conn) == {"B": "22"}

    def cancel(symbol):
        watchlist.edit(conn, symbol, True)
        watchlist.edit(conn, symbol, False)
        return "111"

    monkeypatch.setattr(watchlist, "resolve", cancel)
    watchlist.edit(conn, "C", False)
    watchlist.resolve_next(conn)
    assert watchlist.active(conn) == {"B": "22"}
    assert watchlist.listing(conn)[-1]["symbol"] == "C"


def test_authenticated_watchlist_command_is_versioned_and_idempotent(database, monkeypatch):
    from contextlib import nullcontext
    from uuid import uuid4

    from fastapi.testclient import TestClient

    from trader import api

    conn = database
    monkeypatch.setattr(db, "connect", lambda: nullcontext(conn))
    monkeypatch.setattr(api, "digest", lambda token: "session")
    monkeypatch.setattr(api, "snapshot", lambda c, session: watchlist.listing(c))
    conn.execute("INSERT INTO sessions VALUES('session','csrf',now()+interval '1 hour')")
    with TestClient(api.app, base_url="https://127.0.0.1") as client:
        client.cookies.set(api.COOKIE, "test")
        body = {"version": 0, "profile": "paper", "symbol": "NEW", "archive": False}
        headers = {"Idempotency-Key": str(uuid4())}

        def post():
            with conn.transaction():
                return client.post("/api/watchlist", headers=headers, json=body)

        assert post().status_code == 403
        headers["X-CSRF-Token"] = "csrf"
        assert post().json()[0]["symbol"] == "NEW"
        assert post().status_code == 200
        assert db.control(conn)["version"] == 1
        headers["Idempotency-Key"] = str(uuid4())
        assert post().status_code == 409
        body.update(version=1, archive=True)
        assert post().json() == []
        body.update(symbol="INVALID?symbol=OTHER")
        assert post().status_code == 422
