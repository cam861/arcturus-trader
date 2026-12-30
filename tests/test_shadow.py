"""Book B rejects keep their own paper balance and their original filter evidence."""

import csv
import io
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from unittest.mock import MagicMock, patch

import pytest

from trader import books, config, engine, reports, risk, strategy

NOW = datetime(2026, 12, 29, 15, 10, 4, tzinfo=UTC)
DAY = NOW.date()
CLOSE = NOW.replace(hour=21, minute=0, second=0)


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


@pytest.fixture(autouse=True)
def forward(monkeypatch):
    monkeypatch.setattr(config, "FORWARD", True)
    monkeypatch.setattr(engine, "datetime", Clock)
    monkeypatch.setattr(books, "datetime", Clock)


def signal(portfolio="B"):
    candidate = {
        "id": "key",
        "session": DAY.isoformat(),
        "sector": "Software",
        "symbol": "XYZ",
        "ask": "101",
        "bid": "100.99",
        "stop": "100",
        "target": "103",
        "fx": "1.5",
        "quoted_at": NOW.isoformat(),
        "expires_at": (NOW + timedelta(seconds=41)).isoformat(),
        "run_id": None,
    }
    evidence = {
        "samples": 20,
        "relative_volume": "0.42",
        "vwap_distance_bps": "4",
        "spread_bps": "1",
        "market_bps": "-6",
        "sector_bps": "-3",
        "close": "101",
        "high": "100.5",
        "bar_end": NOW.isoformat(),
    }
    return {"candidate": candidate, "evidence": evidence, "portfolio": portfolio, "blocked": None}


def test_boundaries_and_frozen_measurements():
    good = {
        "samples": 5,
        "relative_volume": "1",
        "vwap_distance_bps": "0",
        "market_bps": "0",
        "sector_bps": "0",
        "spread_bps": "15",
    }
    assert not strategy.failed_filters(good)
    bad = dict(
        good,
        samples=4,
        relative_volume="0.9999",
        vwap_distance_bps="-1",
        market_bps="-2",
        sector_bps="-3",
        spread_bps="15.0001",
    )
    failures = strategy.failed_filters(bad)
    assert [f["key"] for f in failures] == list(good)
    assert [f["reason"] for f in failures] == strategy.filters(bad)
    assert failures[1]["value"] == "0.9999" and failures[1]["limit"] == 1
    assert failures[-1]["required"] == "≤"


@pytest.mark.parametrize("book", ["A", "C", "D"])
def test_only_b_rejections_create_a_shadow(book):
    item = signal(book)
    assert books.shadow_plan(None, item, strategy.failed_filters(item["evidence"]), NOW) is None


def test_no_trades_for_ordinary_approvals_or_nonforward(monkeypatch):
    assert books.shadow_plan(None, signal(), [], NOW) is None
    monkeypatch.setattr(config, "FORWARD", False)
    assert books.shadow_plan(None, signal(), [{}], NOW) is None
    with pytest.raises(ValueError):
        books.enqueue(None, signal()["candidate"], books.SHADOW, False)


@pytest.mark.parametrize("why", ["inputs", "stale", "missing", "capacity"])
def test_unexecutable_candidates_keep_reasons_but_never_fill(why):
    item = signal()
    if why == "inputs":
        item["blocked"] = "Entry window closed"
    if why == "missing":
        item["evidence"]["sector_bps"] = None
    if why == "stale":
        item["candidate"]["quoted_at"] = (NOW - timedelta(seconds=3)).isoformat()
    with patch.object(
        books, "capacity", side_effect=risk.PaperError("Position cap reached.")
    ) as cap:
        result = books.shadow_plan(None, item, strategy.failed_filters(item["evidence"]), NOW)
    assert result["blocked"] and "plan" not in result
    assert len(result["filters"]) == 3
    assert cap.call_count == (why == "capacity")


def test_b_and_c_share_one_rejection_and_no_order_or_model_call():
    item = signal()
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = None
    with (
        patch.object(engine.db, "connect") as connect,
        patch.object(engine.analyst, "review") as review,
        patch.object(engine.paper, "reserve") as reserve,
        patch.object(books, "capacity", return_value=risk.Capacity(*[D(5000)] * 4)) as cap,
    ):
        connect.return_value.__enter__.return_value = conn
        engine.decide(item)
        engine.decide({**item, "portfolio": "C", "candidate": {**item["candidate"], "id": "key2"}})
        conn.execute.return_value.fetchone.return_value = {"exists": True}
        engine.decide(item)
    review.assert_not_called()
    reserve.assert_not_called()
    cap.assert_called_once_with(conn, "S", "Software", DAY, D("1.5"))
    inserts = [
        call.args[1]
        for call in conn.execute.call_args_list
        if "INSERT INTO virtual_trades" in call.args[0]
    ]
    assert len(inserts) == 1 and inserts[0][:4] == ("key", "S", DAY.isoformat(), True)
    decisions = [
        call.args[1]
        for call in conn.execute.call_args_list
        if "INSERT INTO decisions" in call.args[0]
    ]
    assert all(d[4] == "blocked" for d in decisions)
    assert len(decisions[0][-2].obj["shadow"]["filters"]) == 3
    assert "shadow" not in decisions[1][-2].obj and "shadow" not in item["evidence"]


@pytest.mark.parametrize(("portfolio", "hypothetical"), [("S", True), ("B", False), ("C", False)])
def test_balances_compound_within_portfolio_only(portfolio, hypothetical):
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = {
        "pnl": D(100),
        "day_pnl": D(100),
        "week_pnl": 0,
        "day_loss": 0,
        "week_loss": 0,
    }
    conn.execute.return_value.fetchall.return_value = [
        {
            "session": DAY,
            "sector": "Software",
            "quantity": 2,
            "entry": D(100),
            "mark": D(102),
            "entry_fx": D("1.5"),
            "risk_aud": D(10),
        }
    ]
    c = books.capacity(conn, portfolio, "Software", DAY, D("1.5"))
    assert c.equity == 5106 and c.risk == 10 and c.sector == 306 and c.buying_power == 4800
    closed, active = conn.execute.call_args_list
    assert closed.args[1][-3:-1] == (portfolio, hypothetical)
    assert active.args[1] == (portfolio, hypothetical)
    assert "hypothetical=%s" in active.args[0] and "hypothetical=%s" in closed.args[0]


def test_wait_for_new_quote_and_expire_on_deadline():
    conn = MagicMock()
    row = {
        "portfolio": "S",
        "decision": "key",
        "symbol": "XYZ",
        "status": "waiting",
        "session": DAY,
        "expiry": NOW + timedelta(seconds=1),
        "after_at": NOW,
        "marked_at": None,
    }
    conn.execute.return_value.fetchall.return_value = [row]
    books.step(conn, {"XYZ": {"quoted_at": NOW.isoformat()}}, D("1.5"), DAY, CLOSE)
    assert conn.execute.call_count == 1
    row["expiry"] = NOW
    books.step(conn, {}, D("1.5"), DAY, CLOSE)
    assert "status='expired'" in conn.execute.call_args.args[0]


@pytest.mark.parametrize(
    ("bid", "why"), [("99.9", "stop"), ("103.2", "target"), ("101.8", "session close")]
)
def test_shadow_exits_use_the_same_bid_fx_and_fees(bid, why):
    conn = MagicMock()
    row = {
        "portfolio": "S",
        "decision": "key",
        "symbol": "XYZ",
        "status": "open",
        "session": DAY,
        "target": D(103),
        "stop": D(100),
        "after_at": NOW - timedelta(seconds=2),
        "marked_at": None,
        "entry": D(101),
        "entry_fx": D("1.5"),
        "quantity": 3,
    }
    conn.execute.return_value.fetchall.return_value = [row]
    close = NOW + timedelta(minutes=10) if why == "session close" else CLOSE
    books.step(
        conn,
        {"XYZ": {"quoted_at": NOW.isoformat(), "bid": bid, "ask": str(D(bid) + D("0.01"))}},
        D("1.6"),
        DAY,
        close,
    )
    sql, values = conn.execute.call_args.args
    assert "status='closed'" in sql and sql.count("%s") == len(values)
    assert values[3] == why and values[4] == D(bid) * 3 * D("1.6") - D(303) * D("1.5") - D("3.1")


def test_flat_csv_and_missing_results_stay_distinct():
    item = signal()
    checks = strategy.failed_filters(item["evidence"])
    data = {
        "at": NOW,
        "session": DAY,
        "portfolio": "B",
        "id": "key",
        "symbol": "XYZ",
        "setup": {**item["candidate"], "bar_end": NOW.isoformat()},
        "shadow": {"filters": checks, "blocked": None, "plan": {"quantity": 2}},
    }
    trade = {
        "decision": "key",
        "portfolio": "S",
        "hypothetical": True,
        "status": "closed",
        "quantity": 2,
        "entry_fx": D("1.5"),
        "exit_fx": D("1.6"),
        "net_aud": D("-1.2"),
    }
    rows = reports.shadow_rows([data], [trade, {**trade, "portfolio": "C", "net_aud": D(200)}], NOW)
    assert len(rows) == 1 and rows[0]["net_aud"] == "-1.2" and D(rows[0]["fees_aud"]) == D("3.1")
    assert len(rows[0]["checks"]) == 3 and rows[0]["quantity"] == 2
    result = dict.fromkeys(("version", "profile", "account", "start", "end", "as_of"), "v")
    (csvrow,) = csv.DictReader(io.StringIO(reports.export({**result, "shadow": rows}, "shadow")))
    assert json.loads(csvrow["checks"]) == checks
    (expired,) = reports.shadow_rows(
        [data], [{**trade, "status": "expired", "quantity": None}], NOW
    )
    assert (
        expired["quantity"] is None
        and expired["planned_quantity"] == 2
        and expired["net_aud"] is None
    )
    (blocked,) = reports.shadow_rows(
        [{**data, "shadow": {"filters": checks, "blocked": "Too much risk"}}], [], NOW
    )
    assert blocked["status"] == "blocked" and blocked["net_aud"] is None


def test_open_mark_and_missing_close_never_contribute_to_realised_net():
    item = signal()
    d = {
        "id": "key",
        "portfolio": "B",
        "session": DAY,
        "symbol": "XYZ",
        "at": NOW,
        "shadow": {"filters": strategy.failed_filters(item["evidence"]), "blocked": None},
        "setup": {**item["candidate"], "bar_end": NOW.isoformat()},
    }
    trade = {
        "decision": "key",
        "portfolio": "S",
        "hypothetical": True,
        "status": "open",
        "entry": D(100),
        "entry_fx": D("1.5"),
        "mark_fx": D("1.6"),
        "mark": D(101),
        "quantity": 2,
    }
    (now,) = reports.shadow_rows([d], [trade], NOW)
    (late,) = reports.shadow_rows([d], [trade], CLOSE)
    assert now["net_aud"] is None and D(now["open_aud"]) == D("23.2")
    assert late["status"] == "unresolved" and late["net_aud"] is None


def test_shadow_order_resizes_at_next_quote_then_checks_concurrent_cap():
    conn = MagicMock()
    row = {
        "portfolio": "S",
        "decision": "key",
        "symbol": "XYZ",
        "sector": "Software",
        "status": "waiting",
        "session": DAY,
        "after_at": NOW - timedelta(seconds=1),
        "marked_at": None,
        "expiry": NOW + timedelta(seconds=30),
        "stop": D(100),
        "target": D(103),
    }
    conn.execute.return_value.fetchall.return_value = [row]
    quotes = {"XYZ": {"quoted_at": NOW.isoformat(), "bid": "101.99", "ask": "102.00"}}
    cap = risk.Capacity(*[D(5000)] * 4)
    with patch.object(books, "capacity", return_value=cap) as sizing:
        books.step(conn, quotes, D("1.5"), DAY, CLOSE)
        sql, values = conn.execute.call_args.args
        assert "status='open'" in sql and sql.count("%s") == len(values)
        assert values[3] == risk.size(cap, D(102), D(100), D("1.5"), forward=True)["quantity"]
        sizing.return_value = risk.Capacity(*[D(5000)] * 4, count=3)
        books.step(conn, quotes, D("1.5"), DAY, CLOSE)
        sql, values = conn.execute.call_args.args
        assert "status='blocked'" in sql and values[0] == "Position cap reached."


def test_report_keeps_shadow_out_of_b_c_and_older_exports():
    item = signal()
    decisions = [
        {
            "id": "key",
            "session": DAY,
            "symbol": "XYZ",
            "at": NOW,
            "portfolio": "B",
            "verdict": "blocked",
            "shadow": {"filters": strategy.failed_filters(item["evidence"]), "blocked": None},
            "setup": {**item["candidate"], "bar_end": NOW.isoformat()},
        }
    ]
    entries = [
        {
            "decision": "key",
            "portfolio": "S",
            "hypothetical": True,
            "status": "closed",
            "quantity": 2,
            "entry_fx": D(1),
            "exit_fx": D(1),
            "net_aud": D(125),
        }
    ]
    conn = MagicMock()

    def execute(sql, args):
        obj = MagicMock()
        obj.fetchall.return_value = (
            decisions
            if "FROM decisions WHERE session" in sql
            else entries
            if "FROM virtual_trades v JOIN decisions" in sql
            else []
        )
        return obj

    conn.execute.side_effect = execute
    with patch.object(
        reports.db, "control", return_value={"account": None, "account_digest": None}
    ):
        data = reports.build(conn, DAY, DAY)
    assert data["shadow"][0]["net_aud"] == "125"
    assert not data["trades"] and not data["outcomes"] and not data["reviews"]
    assert "shadow" not in data["decisions"][0]
    assert all(b["trades"] == 0 for b in data["books"])
