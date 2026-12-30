"""Offline evidence checks. No connection to the running paper stack."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from trader import feed, history, qualification, qualification_check

DAY = date(2026, 12, 30)
OPEN, CLOSE = qualification.window(DAY)


def bars():
    return [
        {
            "at": OPEN + timedelta(minutes=i),
            "open": Decimal(10),
            "high": Decimal(11),
            "close": Decimal(12 if i == 19 else 10),
            "volume": Decimal(1),
            "vwap": Decimal(10),
            "complete": True,
        }
        for i in range(390)
    ]


@pytest.mark.parametrize("missing", [20, 389])
def test_missing_executable_minute_cannot_be_substituted(missing):
    live = bars()
    live.pop(missing)
    row, _, _ = qualification.compare("A", DAY, live, bars(), "rev")
    assert row["matched"] == 1
    assert row["observed_fills"] is None


def test_raw_archive_cannot_cover_a_different_minute(monkeypatch):
    live = [{**r, "archive": "same"} for r in bars()[:2]]
    monkeypatch.setattr(feed, "bars", lambda *_: live)
    monkeypatch.setattr(feed, "_recorded", lambda _, m, t, d: t == OPEN)
    monkeypatch.setattr(qualification, "reference", lambda *_: ("ref", bars()))
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = {"n": 0}
    issues = set()
    list(feed._day(conn, None, "mapping", {"contracts": ["A"]}, DAY, issues, {}))
    assert "Missing or unverified raw recordings" in issues


def test_drift_requires_fill_evidence(monkeypatch, store):
    dates = qualification.cohort(DAY)
    plan = {
        "dates": dates,
        "benchmark": "SPY",
        "contracts": ["SPY", "A", "B"],
        "units_confirmed": True,
        "strategy": "test",
        "thresholds": qualification.THRESHOLDS,
    }
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = {
        "mapping": "current",
        "frozen": OPEN - timedelta(minutes=1),
        "definition": plan,
    }
    now = datetime.fromisoformat(dates[-1]).replace(tzinfo=UTC) + timedelta(days=8)
    monkeypatch.setattr(feed, "datetime", MagicMock(now=lambda _: now))
    row, closes, vwaps = qualification.compare("A", DAY, bars(), bars(), "test")

    def day(_conn, _store, _mapping, plan, session, *_):
        for symbol in plan["contracts"]:
            data = {**row, "symbol": symbol, "date": session.isoformat()}
            if data["date"] > dates[-1]:
                data["observed_fills"] = None
            yield data, closes, vwaps

    monkeypatch.setattr(feed, "_day", day)
    reviewed = feed.qualify(conn)
    assert reviewed["status"] == "Inconclusive"
    assert "drift" in reviewed["reason"]


def test_freeze_is_preopen_bound_to_actual_plan_and_redacted():
    plan = {
        "account": "private-account",
        "store": "private-store",
        "dates": qualification.cohort(DAY),
        "contracts": {"SPY": "1", "A": "2", "B": "3"},
        "benchmark": "SPY",
        "units_confirmed": True,
        "multiplier": 1,
    }
    market = {
        "mapping": history._hash(history._json(plan)),
        "status": "streaming",
        "symbols": [
            {"symbol": s, "conid": c, "realtime": True, "bid": "private-price"}
            for s, c in plan["contracts"].items()
        ],
        "qualification": qualification.blank("private-message"),
    }
    current = {"profile": "paper", "store": {"ready": True}}
    before = OPEN - timedelta(minutes=1)
    frozen = {"definition": plan.copy(), "frozen": before}

    def check():
        return qualification_check.inspect(plan, frozen, market, current, None, before)

    data = check()
    assert data["ready"] and data["qualification"]["status"] == "Inconclusive"
    assert "private-" not in str(data)
    frozen["frozen"] = OPEN
    assert not check()["ready"]
    frozen["frozen"] = before
    frozen["definition"]["store"] = "other"
    assert not check()["ready"]
    frozen["definition"] = plan.copy()
    plan["account"] = "other"
    assert not check()["ready"]


def test_coverage_counts_only_closed_raw_minutes():
    conn = MagicMock()
    conn.execute.return_value.fetchone.side_effect = [
        {"received": 2, "complete": 1, "unarchived": 1},
        {"n": 1},
    ]
    observed = qualification_check.raw_coverage(
        conn, "current", ["SPY", "A", "B"], DAY, OPEN + timedelta(minutes=2)
    )
    assert observed == {
        "date": DAY.isoformat(),
        "expected": 3,
        "received": 2,
        "complete": 1,
        "incomplete": 1,
        "missing": 1,
        "unarchived": 1,
        "incidents": 1,
    }
    reads = [c.args[0] for c in conn.execute.call_args_list]
    assert "FROM feed_minutes" in reads[0]
    assert all("forward_repairs" not in sql for sql in reads)


def test_thresholds_and_no_trigger_gate():
    def evaluate(close=2, vwap=5, volume=-5, observed=1000, signals=1, matched=1):
        row = {
            "expected": 1000,
            "observed": observed,
            "valid": True,
            "divergent": [],
            "signals": signals,
            "matched": matched,
            "volume_pct": volume,
            "observed_fills": {},
        }
        return qualification.summarize([row] * 20, [close], [vwap], 20, 1, set())["status"]

    assert evaluate() == "Pass"
    assert evaluate(close=-2.01) == "Fail"
    assert evaluate(vwap=5.01) == "Fail"
    assert evaluate(volume=5.01) == "Fail"
    assert evaluate(observed=999) == "Fail"
    assert evaluate(signals=100, matched=97) == "Fail"
    assert evaluate(signals=0, matched=0) == "Inconclusive"


def test_cli_codes_and_masked_failure(monkeypatch, capsys):
    def fail(_):
        raise OSError("private-journal")

    monkeypatch.setattr(qualification_check, "check", fail)
    assert qualification_check.main([]) == 1
    assert "private-journal" not in capsys.readouterr().out
    monkeypatch.setattr(qualification_check, "check", lambda d: {"ready": d == DAY})
    assert qualification_check.main([DAY.isoformat()]) == 0
    with pytest.raises(SystemExit) as exc:
        qualification_check.main(["invalid"])
    assert exc.value.code == 2


def test_postgres_persisted_plans_and_raw_coverage(monkeypatch, store):
    import os

    import psycopg
    from psycopg.rows import dict_row

    from trader import db, engine, recovery, watchlist

    dsn = os.getenv("WATCHLIST_TEST_DSN")
    if not dsn:
        pytest.skip("Set WATCHLIST_TEST_DSN for PostgreSQL collection checks")
    monkeypatch.setenv("FEED_START", DAY.isoformat())
    monkeypatch.setenv("FEED_VOLUME_MULTIPLIER", "1")
    monkeypatch.setenv("BENCHMARK", "SPY")
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        conn.execute("SET search_path TO pg_temp")
        for ddl in (db.SCHEMA, engine.SCHEMA, watchlist.SCHEMA, feed.SCHEMA, recovery.SCHEMA):
            conn.execute(ddl)
        conn.execute(
            "INSERT INTO control(profile,account_digest) VALUES('paper','private-account')"
        )
        watchlist.seed(conn, {"SPY": "1", "A": "2", "B": "3"})
        plan = feed._plan(conn, db.control(conn))
        old = feed._freeze(conn, {**plan, "multiplier": 100})
        mapping = feed._freeze(conn, plan)
        feed._state(conn, mapping, 1, "waiting", "test")
        conn.execute(
            """INSERT INTO forward_repairs(mapping,symbol,at,source,reason,digest,factor,
                op,hi,lo,cl,volume,vwap) VALUES(%s,'A',%s,'test','gap','test',1,1,1,1,1,1,1)""",
            (mapping, OPEN),
        )
        conn.commit()
        monkeypatch.setattr(db, "connect", lambda: conn)
        clock = MagicMock(now=lambda _: CLOSE + timedelta(hours=1))
        monkeypatch.setattr(qualification_check, "datetime", clock)
        result = qualification_check.check(DAY)
        assert not result["ready"] and result["mapping"] == result["configured_mapping"]
        assert result["coverage"]["missing"] == 390 * 3
        assert result["previous_plans"][0]["mapping"] == old
        assert "private-account" not in str(result)
