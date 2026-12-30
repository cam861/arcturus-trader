"""Read-only forward preflight. Inspect stored history first, then sample current quotes."""

import argparse
import json
from datetime import UTC, date, datetime, timedelta

from . import config, db, feed, feed_stream, history, qualification, strategy, watchlist
from .storage import HistoryError, Store

MINUTE = timedelta(minutes=1)


def histories(store, symbols, session):
    """Check every scheduled entry boundary against the same prefixes as baseline()."""
    opening, closing = qualification.window(session)
    ends = range(20, (closing - opening) // MINUTE - 30, 5)
    dates = history._sessions(session - timedelta(days=50), session - timedelta(days=1))[-20:]
    windows = {day: qualification.window(date.fromisoformat(day)) for day in dates}
    results = {}
    for symbol in symbols:
        counts = dict.fromkeys(ends, 0)
        exceptions = {}
        invalid = False
        for day, (start, end) in windows.items():
            try:
                _, rows = qualification.reference(store, symbol, start.date())
            except FileNotFoundError:
                exceptions[day] = "missing"
                continue
            except (HistoryError, KeyError, ValueError, TypeError, OSError):
                # The scanner discards the whole baseline for an unverified reference.
                exceptions[day] = "unverified"
                invalid = True
                continue
            offset = 0
            volume = 0
            for row in rows:
                if row["at"] != start + offset * MINUTE:
                    break
                offset += 1
                volume += row["volume"]
                if offset in counts and volume > 0:
                    counts[offset] += 1
            if offset != (end - start) // MINUTE:
                gap = (start + offset * MINUTE).astimezone(history.NY)
                exceptions[day] = f"prefix ends at {gap:%H:%M} ET (exclusive)"
        results[symbol] = {
            "complete_sessions": len(dates) - len(exceptions),
            "exceptions": exceptions,
            "samples_at_first_entry": 0 if invalid else counts[20],
            "minimum_samples": 0 if invalid else min(counts.values()),
            "first_insufficient_minutes": next((n for n in ends if invalid or counts[n] < 5), None),
        }
    return results


def _age(stamp, now):
    return (now - datetime.fromisoformat(stamp)).total_seconds() if stamp else None


def inspect(session, current, plan, market, raw, pending, coverage, now):
    mapping = history._hash(history._json(plan))
    issues = []
    if market["mapping"] != mapping:
        issues.append("Active feed mapping differs from worker configuration")
    if market["status"] != "streaming" or not current["worker_online"]:
        issues.append("Feed or worker offline")
    if not plan["units_confirmed"]:
        issues.append("Unconfirmed cumulative volume multiplier")
    active = plan["contracts"]
    benchmark = plan["benchmark"]
    if benchmark != "SPY" or benchmark not in active or strategy.classify(benchmark) != "Benchmark":
        issues.append("Check SPY benchmark and sector mapping")
    if session != now.astimezone(history.NY).date():
        issues.append("Live snapshot is not from the requested New York session date")

    broker = current["broker"] or {}
    age = _age(broker.get("synced_at"), now)
    fallback = broker.get("fx_source") == "ibkr-audusd-midpoint-simulation"
    fx_ok = bool(
        current["broker_status"] == "connected"
        and age is not None
        and 0 <= age <= 35
        and current["fx"]
        and current["fx"] == strategy.fx_rate(broker)
        and (not fallback or (config.FORWARD and not config.LIVE))
    )
    if not fx_ok:
        issues.append("Missing, stale or inconsistent AUD per USD")
    quotes = {r["symbol"]: r for r in market["symbols"]}
    rows = {}
    for symbol, conid in active.items():
        q = quotes.get(symbol, {})
        observed = raw.get(symbol, {})
        age_volume = _age(observed.get("volume_at"), now)
        sector = strategy.classify(symbol)
        role = "tradable"
        if symbol == benchmark or sector == "Benchmark":
            role = "benchmark"
        elif not sector:
            role = "observation"
        reasons = []
        if observed.get("conid") != conid or observed.get("symbol") != symbol:
            reasons.append("Contract not verified")
        if not q.get("realtime"):
            reasons.append("Type 1 unavailable")
        missing = [name for name in ("bid", "ask", "last") if not q.get(name)]
        if missing:
            reasons.append("Missing " + ", ".join(missing))
        if not strategy.valid_quote(q, now):
            reasons.append("No valid two-sided quote within 2 s")
        if age_volume is None or not 0 <= age_volume <= feed_stream.MAX_AGE:
            reasons.append("No recent cumulative volume tick")
        rows[symbol] = {
            "role": role,
            "sector": sector,
            "volume_age_s": age_volume,
            "quote_age_s": _age(q.get("at"), now),
            "feed_issues": reasons,
            "history": coverage.get(symbol),
        }
    for symbol in pending:
        rows[symbol] = {"role": "observation", "feed_issues": ["Unresolved contract"]}
    eligible = 0
    for symbol, row in rows.items():
        if row["role"] == "observation":
            row["reason"] = "Unresolved contract" if symbol in pending else "Missing rule sector"
            continue
        if row["role"] == "benchmark":
            row["reason"] = "Benchmark excluded from entries"
            continue
        peers = [s for s in active if s != symbol and rows[s]["sector"] == row["sector"]]
        row["peers"] = peers
        blockers = []
        if not any(not rows[s]["feed_issues"] for s in peers):
            blockers.append("No available sector peer")
        if benchmark not in active or rows[benchmark]["feed_issues"]:
            blockers.append("Benchmark feed unavailable")
        prior = row["history"]
        if prior is None or prior["samples_at_first_entry"] < 5:
            blockers.append("Insufficient same-time history at first entry")
        row["context_issues"] = blockers
        row["eligible"] = not (issues or blockers or row["feed_issues"])
        eligible += int(row["eligible"])
    return {
        "session": session.isoformat(),
        "checked_at": now.isoformat(),
        "pre_open": now < qualification.window(session)[0],
        "mapping": market["mapping"],
        "configured_mapping": mapping,
        "multiplier": plan["multiplier"],
        "units_confirmed": plan["units_confirmed"],
        "fx": {"fresh": fx_ok, "snapshot_age_s": age, "simulation_midpoint": fallback},
        "issues": issues,
        "symbols": rows,
        "eligible_count": eligible,
        "ready": bool(eligible)
        and all(
            not r["feed_issues"]
            and not r.get("context_issues")
            and r["history"]
            and r["history"]["complete_sessions"] == 20
            and r["history"]["minimum_samples"] >= 5
            for r in rows.values()
        ),
    }


def check(session):
    if config.LIVE or not config.FORWARD or not qualification.window(session):
        return {"ready": False, "issues": ["Requires a paper simulation and XNYS session"]}
    with db.connect() as conn:
        conn.read_only = True
        symbols = watchlist.active(conn)
    coverage = histories(Store(), symbols, session)
    with db.connect() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        current = db.control(conn)
        if current["profile"] != "paper":
            raise ValueError("Wrong profile")
        plan = feed._plan(conn, current)
        pending = [
            r["symbol"]
            for r in conn.execute(
                "SELECT symbol FROM watchlist WHERE NOT archived AND conid IS NULL ORDER BY ordinal"
            )
        ]
        market = feed.snapshot(conn)
        state = conn.execute("SELECT quotes FROM feed_state").fetchone()
        raw = state["quotes"] if state else {}
        return inspect(session, current, plan, market, raw, pending, coverage, datetime.now(UTC))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", nargs="?", type=date.fromisoformat, default=strategy.session())
    args = parser.parse_args()
    try:
        report = check(args.session)
    except Exception as exc:  # noqa: BLE001 - redact connection and storage diagnostics
        report = {"ready": False, "issues": [f"Preflight unavailable ({type(exc).__name__})"]}
    print(json.dumps(report, indent=2))
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
