"""Read-only checks inside the deployed paper web and worker containers."""

import json
import os
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path

from . import books, config, db, feed, paper, recovery, reports, strategy, watchlist
from .storage import HistoryError, Store


def journal(conn):
    # The 29 Dec rebuild followed the first two experiment days. Check their
    # actual rows, plus an empty interval, without returning identities or prices.
    prior = date(2026, 12, 29)
    saved = reports.build(conn, prior, prior)
    empty = reports.build(conn, date(2026, 12, 25), date(2026, 12, 25))
    columns = conn.execute("""
        SELECT column_name FROM information_schema.columns
        WHERE table_schema='public' AND table_name='virtual_trades'
          AND ((column_name='mark_fx' AND data_type='numeric' AND is_nullable='YES')
            OR (column_name='floor_override' AND data_type='boolean'
                AND is_nullable='NO' AND column_default='false'))
    """).fetchall()
    counts = conn.execute("""
        SELECT (SELECT count(*) FROM events WHERE id <= 866) AS earlier_events,
               (SELECT count(*) FROM experiment_days
                WHERE session IN ('2026-12-28','2026-12-29')) AS earlier_days,
               (SELECT count(*) FROM virtual_trades WHERE session='2026-12-29') AS earlier_trades,
               (SELECT count(*) FROM pg_locks WHERE locktype='advisory'
                AND classid=0 AND objid=8101 AND objsubid=1 AND granted
                AND database=(SELECT oid FROM pg_database WHERE datname=current_database()))
                AS worker_locks
    """).fetchone()
    listing = watchlist.listing(conn)
    active = [r for r in listing if not r["archived"]]
    return {
        **counts,
        "schema": len(columns) == 2,
        "prior_books": sorted(d["portfolio"] for d in saved["decisions"]),
        "reports": books.SHADOW == "S"
        and all(
            kind in reports.KINDS
            and not empty[kind]
            and reports.export(saved, kind).startswith("version,profile,account,")
            for kind in ("reviews", "shadow")
        ),
        "active": len(active),
        "archived": len(listing) - len(active),
        "with_exchange": sum(bool(r["exchange"]) for r in active),
        "with_reference": sum(bool(r["reference_data"]) for r in active),
    }


def check(service):
    if not (
        config.PROFILE == "paper"
        and recovery.enabled()
        and os.getenv("PAPER_EXECUTION") == "disabled"
        and os.getenv("PAPER_REVIEWED_MAPPING") == ""
    ):
        raise ValueError("Unsafe deployment")
    with db.connect() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        state = db.control(conn)
        if state["profile"] != "paper" or not paper.can_disconnect(conn):
            raise ValueError("Unexpected account mode or active paper run")
        data = journal(conn)
        market = feed.snapshot(conn)
    now = datetime.now(UTC)
    broker = state["broker"] or {}
    synced = broker.get("synced_at")
    checked = state["store_checked"]
    symbols = market["symbols"]
    live = sum(q["realtime"] for q in symbols)
    checks = {
        "schema": data["schema"],
        "journal": data["earlier_events"] == 866
        and data["earlier_days"] == 2
        and data["earlier_trades"] == 2
        and data["prior_books"] == ["B", "C"],
        "reports": data["reports"],
        "single_worker": state["worker_online"] and data["worker_locks"] == 1,
        "store": bool(
            (state["store"] or {}).get("ready")
            and checked
            and 0 <= (now - checked).total_seconds() < 65
        ),
        "broker_fx": bool(
            state["broker_status"] == "connected"
            and broker.get("profile") == "paper"
            and synced
            and 0 <= (now - datetime.fromisoformat(synced)).total_seconds() <= 35
            and state["fx"]
            and state["fx"] == strategy.fx_rate(broker)
        ),
        "subscriptions": market["status"] == "streaming" and live == data["active"] > 0,
    }
    if service == "worker":
        try:
            Store().verify()
        except HistoryError:
            checks["store"] = False
    return {
        "ready": all(checks.values()),
        "checks": checks,
        "journal": data,
        "checked_at": now.isoformat(),
        "mapping": market["mapping"],
        "type_1": live,
        "source": {
            str(p): sha256(p.read_bytes()).hexdigest()
            for p in [*Path("trader").glob("*.py"), Path("pyproject.toml"), Path("uv.lock")]
        },
    }


if __name__ == "__main__":
    import sys

    print(json.dumps(check(sys.argv[1])))
