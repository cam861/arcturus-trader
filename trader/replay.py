"""Read-only retrospective signal coverage. Does not fabricate intrabar fills or quotes."""

import csv
import io
from datetime import date, timedelta

from . import history, strategy
from .qualification import contiguous


def trigger(rows, session):
    opening, closing = strategy.hours(session)
    length = int((closing - opening).total_seconds() // 60)
    if not contiguous(rows, opening, length):
        return "incomplete", None
    for offset in range(20, length, 5):
        end = opening + timedelta(minutes=offset)
        if end >= closing - timedelta(minutes=30):
            break
        if strategy.breakout(rows[:offset]):
            return "breakout", end.isoformat()
    return "no signal", None


def coverage(root, store_id, job, recorded):
    pinned, tables = history.verified_tables(root, store_id, job["manifest"])
    dataset = pinned["dataset"]
    if dataset["adjusted"] or dataset["timespan"] != "minute" or dataset["symbol"] != job["symbol"]:
        raise history.HistoryError("Replay requires unadjusted minute history for this symbol.")
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        (
            "manifest",
            "strategy",
            "symbol",
            "session",
            "minute_bars",
            "historical",
            "confirmed_at",
            "observed_A_at",
            "observed_A_verdict",
            "comparison",
        )
    )
    parts = {part["date"]: table for part, table in zip(pinned["parts"], tables, strict=True)}
    for day in history._sessions(date.fromisoformat(job["start"]), date.fromisoformat(job["end"])):
        table = parts.get(day)
        rows = [] if table is None else [{**r, "at": r["event_time"]} for r in table.to_pylist()]
        session = date.fromisoformat(day)
        status, at = trigger(rows, session)
        actual = recorded.get(session, {})
        observed = actual.get("bar_end")
        comparison = (
            "unknown"
            if status == "incomplete"
            else "same trigger"
            if observed and observed == at
            else "different trigger"
            if observed and at
            else "observation only"
            if observed
            else "no recorded trigger"
            if at
            else "neither"
        )
        writer.writerow(
            (
                job["manifest"],
                strategy.VERSION,
                job["symbol"],
                day,
                len(rows),
                status,
                at,
                observed,
                actual.get("verdict"),
                comparison,
            )
        )
    return output.getvalue()
