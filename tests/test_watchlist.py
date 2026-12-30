"""Watchlist controls and streaming transitions. No external broker requests."""

import asyncio
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from queue import Empty, Queue
from unittest.mock import AsyncMock, Mock

import httpx
import psycopg
import pytest
from ib_async import ContractDetails, RequestError, Stock, TickData
from psycopg.rows import dict_row

from trader import broker, db, engine, feed, feed_stream, history, library, paper, watchlist


@pytest.fixture
def session(monkeypatch):
    with asyncio.Runner() as runner:
        runner.get_loop()
        session = broker.Session("DU1234567", 0)
        session.ready = True
        session.ib.isConnected = Mock(return_value=True)
        session.ib.client.getReqId = Mock()
        session.ib.client.reqMktData = Mock()
        session.ib.client.cancelMktData = Mock()
        session.ib.managedAccounts = Mock(return_value=[session.account])
        session.ib.reqContractDetailsAsync = AsyncMock()
        monkeypatch.setattr(broker.gateway, "session", session)
        monkeypatch.setattr(broker.gateway, "call", lambda coro, **kw: runner.run(coro))
        yield session


def test_resolve_only_unique_matching_usd_stock(session):
    details = session.ib.reqContractDetailsAsync
    stock = Stock("TEST", "SMART", "USD", conId=1, primaryExchange="NASDAQ")
    details.return_value = [
        ContractDetails(contract=stock, longName="Test", industry="Tech", category="Chips")
    ]
    assert broker.gateway.call(session.resolve("TEST")) == (
        "1",
        {"exchange": "NASDAQ", "name": "Test", "sector": "Tech", "industry": "Chips"},
    )
    request = details.call_args.args[0]
    assert (request.symbol, request.exchange, request.currency, request.conId) == (
        "TEST",
        "SMART",
        "USD",
        0,
    )
    with pytest.raises(broker.InvalidContract):
        broker.gateway.call(session.subscribe("TEST", "2"))
    for choices in (
        [],
        [stock, stock],
        [Stock("TEST", "SMART", "CAD", conId=2)],
        [Stock("OTHER", "SMART", "USD", conId=1)],
        [Stock("TEST", "SMART", "USD")],
    ):
        details.return_value = [ContractDetails(contract=c) for c in choices]
        with pytest.raises(broker.InvalidContract):
            broker.gateway.call(session.resolve("TEST"))
    details.side_effect = RequestError(1, 200, "No security definition")
    with pytest.raises(broker.InvalidContract):
        broker.gateway.call(session.resolve("TEST"))
    session.ib.client.reqMktData.assert_not_called()


def test_stream_fields_and_delayed_mode(session):
    stock = Stock("TEST", "SMART", "USD", conId=1)
    session.ib.reqContractDetailsAsync.return_value = [ContractDetails(contract=stock)]
    broker.gateway.call(session.subscribe("TEST", "1"))
    ticker = session.tickers["1"]
    ticker.marketDataType = 1
    ticker.time = datetime.now(UTC)
    ticker.ticks = [
        TickData(ticker.time, kind, price, size)
        for kind, price, size in [(1, 10, 1), (2, 12, 1), (4, 11, 1), (8, 0, 345), (9, 99, 1)]
    ]
    ticker.updateEvent.emit(ticker)
    assert session.packets.get_nowait() == {
        "at": ticker.time,
        "subscription": session.subscriptions["1"],
        "mode": 1,
        "conid": "1",
        "symbol": "TEST",
        "bid": 10,
        "ask": 12,
        "last": 11,
        "volume": 345,
    }
    ticker.ticks = [TickData(ticker.time, kind, 0, 0) for kind in (0, 3, 66)]
    ticker.updateEvent.emit(ticker)
    packet = session.packets.get_nowait()
    assert packet["bid"] is packet["ask"] is None and packet["mode"] == 3


def test_subscription_diff_keeps_live_books_and_flushes_partial(store):
    books, closed = {}, []
    feed._update_books(books, {"A": "1", "B": "2", "C": "3"}, 1, closed)
    old = books["1"]
    stamp = datetime(2026, 12, 28, 15, tzinfo=UTC)
    bar = feed_stream.Minute(stamp)
    bar.events.append({"symbol": "B", "price": "42"})
    bar.trade(Decimal(42), Decimal(5))
    bar.last_update = stamp + timedelta(seconds=59)
    books["2"].current = bar
    feed._update_books(books, {"A": "1", "D": "4"}, 1, closed)
    assert books["1"] is old and set(books) == {"1", "4"}
    assert closed == [("B", bar)] and not bar.complete
    digest = feed._archive("previous", stamp, closed)
    assert feed._recorded(store, "previous", stamp, digest)
    feed._update_books(books, {}, 1, [])
    assert not books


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
            {"version": "ibkr-smd-7762-v1"},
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


def test_live_edit_lifecycle_on_one_socket(database, store, session, monkeypatch):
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

    def details(stock):
        stock.conId = {"A": 1, "B": 2}[stock.symbol]
        stock.primaryExchange = "NYSE"
        return [ContractDetails(contract=stock, industry="Finance", category="Banks")]

    session.ib.reqContractDetailsAsync.side_effect = details
    client = session.ib.client
    client.getReqId.side_effect = [101, 102, 103]
    sent = []
    client.reqMktData.side_effect = lambda req, c, *args: sent.append((req, c.symbol))
    client.cancelMktData.side_effect = lambda req: sent.append((req, "cancel"))
    steps = iter([("B", False), ("B", True), ("B", False), ("A", True), ("B", True)])

    def receive(timeout):
        symbol, archive = next(steps)
        with conn.transaction():
            db.control(conn, lock=True)
            watchlist.edit(conn, symbol, archive)
        watchlist.resolve_next(conn)
        raise Empty

    monkeypatch.setattr(session.packets, "get", receive)
    monkeypatch.setattr(feed, "time", Mock(monotonic=Mock(side_effect=range(100))))
    feed._listen(conn, mapping, plan, state, Queue())
    assert sent == [
        (101, "A"),
        (102, "B"),
        (102, "cancel"),
        (103, "B"),
        (101, "cancel"),
        (103, "cancel"),
    ]
    assert not session.tickers and not session.ib.wrapper.reqId2Ticker
    assert conn.execute("SELECT count(*) AS n FROM feed_subscriptions").fetchone()["n"] == 3
    assert not watchlist.active(conn)
    assert all(row["archived"] for row in watchlist.listing(conn))
    for row in watchlist.listing(conn):
        assert (row["exchange"], row["sector"], row["industry"]) == ("NYSE", "Finance", "Banks")


def test_interrupted_minute_preserves_events_but_cannot_qualify(
    database, store, session, monkeypatch
):
    conn = database
    watchlist.seed(conn, {"SPY": "1"})
    stamp = datetime(2026, 12, 28, 15, tzinfo=UTC)
    now = stamp + timedelta(seconds=10)
    monkeypatch.setattr(feed, "datetime", Mock(wraps=datetime, now=Mock(return_value=now)))
    conn.execute(
        """UPDATE control SET broker_status='connected',heartbeat=now(),
                 broker=jsonb_build_object('synced_at',%s::text)""",
        (stamp.isoformat(),),
    )
    state = db.control(conn)
    plan = feed._plan(conn, state)
    mapping = feed._freeze(conn, plan)
    stock = Stock("SPY", "SMART", "USD", conId=1)
    session.ib.reqContractDetailsAsync.return_value = [ContractDetails(contract=stock)]
    session.ib.client.getReqId.return_value = 101
    volumes = iter([100, 110])

    def receive(timeout):
        volume = next(volumes, None)
        if volume is None:
            session._lost()
            raise Empty
        return {
            "symbol": "SPY",
            "conid": "1",
            "at": now,
            "mode": 1,
            "last": 42,
            "volume": volume,
            "subscription": session.subscriptions["1"],
        }

    monkeypatch.setattr(session.packets, "get", receive)
    queue = Queue()
    with pytest.raises(broker.BrokerError, match="interrupted"):
        feed._listen(conn, mapping, plan, state, queue)
    bar = feed.bars(conn, "SPY", stamp.date(), mapping)[0]
    assert bar["volume"] == 10 and not bar["complete"]
    source, at, rows = queue.get_nowait()
    assert source == mapping and at == stamp and len(rows[0][1].events) == 2
    digest = feed._archive(source, at, rows)
    assert feed._recorded(store, mapping, stamp, digest)


def test_lookup_waits_for_login_retries_and_rejects_cancelled_results(
    database, session, monkeypatch
):
    conn = database
    lookup = AsyncMock(side_effect=[TimeoutError("secret"), ("22", {"exchange": "NASDAQ"})])
    monkeypatch.setattr(session, "resolve", lookup)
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
    assert watchlist.listing(conn)[0]["exchange"] == "NASDAQ"

    async def cancel(symbol):
        watchlist.edit(conn, symbol, True)
        watchlist.edit(conn, symbol, False)
        return "111", {}

    monkeypatch.setattr(session, "resolve", cancel)
    watchlist.edit(conn, "C", False)
    watchlist.resolve_next(conn)
    assert watchlist.active(conn) == {"B": "22"}
    assert watchlist.listing(conn)[-1]["symbol"] == "C"

    async def interrupt(symbol):
        session.revision += 1
        return "222", {}

    monkeypatch.setattr(session, "resolve", interrupt)
    watchlist.resolve_next(conn)
    pending = watchlist.listing(conn)[-1]
    assert pending["conid"] is None and pending["error"] is None


def test_authenticated_watchlist_command_is_versioned_and_idempotent(database, monkeypatch):
    from contextlib import nullcontext
    from uuid import uuid4

    from trader import api

    conn = database
    monkeypatch.setattr(db, "connect", lambda: nullcontext(conn))
    monkeypatch.setattr(api, "digest", lambda token: "session")
    monkeypatch.setattr(api, "snapshot", lambda c, session: watchlist.listing(c))
    conn.execute("INSERT INTO sessions VALUES('session','csrf',now()+interval '1 hour')")
    body = {"version": 0, "profile": "paper", "symbol": "NEW", "archive": False}
    headers = {"Idempotency-Key": str(uuid4())}

    async def post():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="https://127.0.0.1"
        ) as client:
            client.cookies.set(api.COOKIE, "test")
            with conn.transaction():
                return await client.post("/api/watchlist", headers=headers, json=body)

    assert asyncio.run(post()).status_code == 403
    headers["X-CSRF-Token"] = "csrf"
    assert asyncio.run(post()).json()[0]["symbol"] == "NEW"
    assert asyncio.run(post()).status_code == 200
    assert db.control(conn)["version"] == 1
    headers["Idempotency-Key"] = str(uuid4())
    assert asyncio.run(post()).status_code == 409
    body.update(version=1, archive=True)
    assert asyncio.run(post()).json() == []
    body.update(symbol="INVALID?symbol=OTHER")
    assert asyncio.run(post()).status_code == 422


def daily_response(*bars):
    return httpx.Response(
        200,
        json={
            "status": "OK",
            "ticker": "TEST",
            "adjusted": True,
            "resultsCount": len(bars),
            "results": bars,
        },
    )


def daily_bar(day, high, low):
    return {
        "t": int(datetime.fromisoformat(day).replace(tzinfo=history.NY).timestamp() * 1000),
        "o": 10,
        "h": high,
        "l": low,
        "c": 11.5,
        "v": 12345,
    }


def test_daily_uses_adjusted_window_and_never_substitutes_an_older_session():
    bars = [daily_bar("2026-01-02", 20, 4), daily_bar("2026-12-23", 12, 8)]

    def get(request):
        assert request.url.path.endswith("/TEST/range/1/day/2025-12-26/2026-12-24")
        assert request.url.params["adjusted"] == "true"
        return daily_response(*bars)

    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        session = date(2026, 12, 24)
        assert watchlist._daily(client, "TEST", session) == {"high_52w": "20", "low_52w": "4"}
        bars.append(daily_bar("2026-12-24", 13, 9))
        assert watchlist._daily(client, "TEST", session)["previous"] == {
            "open": "10",
            "high": "13",
            "low": "9",
            "close": "11.5",
            "volume": "12345",
        }


def test_reference_cache_holiday_partial_failure_and_archive(database):
    conn = database
    watchlist.seed(conn, {"TEST": "1"})
    today = date(2026, 12, 28)  # Monday after Christmas
    calls = []

    def get(request):
        calls.append(request.url.path)
        if request.url.path.startswith("/v2/"):
            return daily_response(daily_bar("2026-12-24", 12, 7))
        return httpx.Response(
            200,
            json={
                "results": {
                    "ticker": "OTHER" if len(calls) == 1 else "TEST",
                    "market": "stocks",
                    "market_cap": 2e9,
                    "sic_description": "Banks",
                }
            },
        )

    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        assert watchlist.refresh_next(conn, client, today)
        data = watchlist.listing(conn)[0]["reference_data"]
        assert data["session"] == "2026-12-24" and data["previous"]["close"] == "11.5"
        assert "market_cap" not in data
        assert not watchlist.refresh_next(conn, client, today)
        conn.execute("UPDATE watchlist SET retry_at=now()")
        assert watchlist.refresh_next(conn, client, today)
        assert len(calls) == 3
        assert not watchlist.refresh_next(conn, client, today)
        assert db.control(conn)["watch_revision"] == 0
        watchlist.edit(conn, "TEST", True)
        assert not watchlist.refresh_next(conn, client, today + timedelta(days=1))
        row = watchlist.listing(conn)[0]
        assert row["industry"] == "Banks" and row["reference_data"]["market_cap"] == 2e9
        watchlist.edit(conn, "TEST", False)
        assert watchlist.refresh_next(conn, client, today + timedelta(days=1))
        updated = watchlist.listing(conn)[0]["reference_data"]
        assert updated["session"] == "2026-12-28" and "previous" not in updated
