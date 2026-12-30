"""Read-only paper collection check. This never freezes a plan or approves orders."""

import argparse
import json
from datetime import UTC, date, datetime, timedelta

from . import config, db, feed, history, qualification, strategy


def raw_coverage(conn, mapping, contracts, day, now):
    """Count the original stream only, allowing two minutes for recording to drain."""
    bounds = qualification.window(day)
    if not bounds or now <= bounds[0]:
        return None
    opened, closed = bounds
    end = min(closed, now - timedelta(minutes=1))
    minutes = max(0, (end - opened) // timedelta(minutes=1))
    counts = conn.execute(
        """SELECT count(*) AS received, count(*) FILTER (WHERE complete) AS complete,
            count(*) FILTER (WHERE archive IS NULL) AS unarchived
        FROM feed_minutes WHERE mapping=%s AND symbol=ANY(%s)
            AND at >= %s AND at < %s""",
        (mapping, list(contracts), opened, opened + timedelta(minutes=minutes)),
    ).fetchone()
    incidents = conn.execute(
        "SELECT count(*) AS n FROM feed_incidents WHERE mapping=%s AND at >= %s AND at < %s",
        (mapping, opened, min(now, closed)),
    ).fetchone()["n"]
    expected = minutes * len(contracts)
    return {
        "date": day.isoformat(),
        "expected": expected,
        "missing": expected - counts["received"],
        "incomplete": counts["received"] - counts["complete"],
        "incidents": incidents,
        **counts,
    }


def inspect(plan, frozen, market, current, coverage, now):
    issues = []
    mapping = market["mapping"]
    configured = history._hash(history._json(plan))
    if not frozen or mapping != configured or frozen["definition"] != plan:
        issues.append("Active frozen plan absent or different from the worker configuration")
    dates = plan["dates"]
    if not dates:
        issues.append("Set FEED_START before the first observation")
    elif not frozen or frozen["frozen"] >= qualification.window(date.fromisoformat(dates[0]))[0]:
        issues.append(
            "No pre-open freeze for this start. Preserve the old window and choose a future start"
        )
    if current["profile"] != "paper" or not plan["account"]:
        issues.append("Paper account unavailable")
    if not (current["store"] or {}).get("ready"):
        issues.append("Recording store unavailable")
    if not plan["units_confirmed"]:
        issues.append("Unconfirmed cumulative volume units")
    contracts = plan["contracts"]
    if plan["benchmark"] not in contracts or len(contracts) < 3:
        issues.append("Need a benchmark and at least two other contracts")
    live = {r["symbol"]: r["conid"] for r in market["symbols"] if r["realtime"]}
    if market["status"] != "streaming" or live != contracts:
        issues.append("Missing real-time subscriptions")
    if coverage and (
        coverage["complete"] != coverage["expected"]
        or coverage["unarchived"]
        or coverage["incidents"]
    ):
        issues.append("Raw session has gaps, unarchived minutes or interruptions")

    report = market["qualification"]
    today = now.astimezone(history.NY).date().isoformat()
    due = [day for day in dates if day < today]
    reviewed = report.get("reviewed_at")
    if due and (
        not reviewed
        or not timedelta() <= now - datetime.fromisoformat(reviewed) <= timedelta(minutes=30)
    ):
        issues.append("Missing or stale daily review")
    if report["sessions"] != len(due) or len(report["days"]) != len(due) * len(contracts):
        issues.append("Daily review coverage incomplete")
    # Copy only counts and statuses, never prices, trade diagnostics or free-text errors.
    days = report["days"]
    monitor = report.get("monitor", [])
    missing = [d for d in days + monitor if d.get("missing_reference")]
    divergent = sum(bool(d.get("divergent")) for d in days + monitor)
    no_fill = sum(
        d.get("signals", 0) > 0 and d.get("observed_fills") is None for d in days + monitor
    )
    if (
        report.get("issues")
        or missing
        or divergent
        or no_fill
        or any(not d["valid"] for d in days + monitor)
    ):
        issues.append("Review reference, raw evidence, trigger divergence or missing fills")
    if report["status"] == "Fail" or (
        len(due) == qualification.REQUIRED and report["status"] != "Pass"
    ):
        issues.append("Qualification has not passed or subsequent drift requires review")
    return {
        "ready": not issues,
        "issues": issues,
        "mapping": mapping,
        "configured_mapping": configured,
        "dates": dates,
        "frozen_at": frozen["frozen"].isoformat() if frozen else None,
        "contracts": len(contracts),
        "realtime": len(live),
        "multiplier": plan["multiplier"],
        "units_confirmed": plan["units_confirmed"],
        "coverage": coverage,
        "qualification": {
            **{
                key: report.get(key)
                for key in (
                    "status",
                    "reviewed_at",
                    "sessions",
                    "required",
                    "expected",
                    "observed",
                    "signals",
                    "matched",
                    *qualification.THRESHOLDS,
                )
            },
            "thresholds": qualification.THRESHOLDS,
            "missing_references": len(missing),
            "divergent_symbol_days": divergent,
            "missing_fill_symbol_days": no_fill,
            "drift_date": monitor[0]["date"] if monitor else None,
        },
    }


def check(session):
    with db.connect() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        current = db.control(conn)
        plan = feed._plan(conn, current)
        market = feed.snapshot(conn, full_report=True)
        mapping = market["mapping"]
        frozen = conn.execute(
            "SELECT frozen,definition FROM feed_plans WHERE mapping=%s", (mapping,)
        ).fetchone()
        now = datetime.now(UTC)
        coverage = None
        if frozen and session.isoformat() in frozen["definition"].get("dates", []):
            coverage = raw_coverage(conn, mapping, frozen["definition"]["contracts"], session, now)
        result = inspect(plan, frozen, market, current, coverage, now)
        result["session"] = session.isoformat()
        result["checked_at"] = now.isoformat()
        result["previous_plans"] = []
        for row in conn.execute(
            """SELECT mapping, frozen, definition, r.report->>'status' AS recorded_status
            FROM feed_plans p LEFT JOIN LATERAL (
                SELECT report FROM feed_reviews WHERE mapping=p.mapping ORDER BY at DESC LIMIT 1
            ) r ON true WHERE mapping<>%s AND definition->'dates' ? %s ORDER BY frozen DESC""",
            (mapping, session.isoformat()),
        ):
            result["previous_plans"].append(
                {
                    "mapping": row["mapping"],
                    "frozen_at": row["frozen"].isoformat(),
                    "recorded_status": row["recorded_status"],
                    "coverage": raw_coverage(
                        conn, row["mapping"], row["definition"]["contracts"], session, now
                    ),
                }
            )
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "session",
        nargs="?",
        type=date.fromisoformat,
        default=strategy.session(),
        metavar="YYYY-MM-DD",
        help="New York day for raw evidence and previous plans (default today)",
    )
    session = parser.parse_args(argv).session
    try:
        if config.LIVE:
            raise ValueError("Requires paper")
        result = check(session)
    except Exception:  # noqa: BLE001 - No driver, filesystem, credential or object-store details in the output.
        result = {
            "ready": False,
            "issues": ["Check paper worker, feed configuration, journal and storage"],
        }
    print(json.dumps(result))
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
