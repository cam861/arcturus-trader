"""Searchable tickers and downloaded coverage. PostgreSQL indexes what the shared drive holds."""

import time

from psycopg.types.json import Jsonb

from . import db, history

SCHEMA = """
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS progress jsonb;
CREATE TABLE IF NOT EXISTS library (
    symbol text NOT NULL,
    timespan text NOT NULL,
    adjusted boolean NOT NULL,
    entry jsonb NOT NULL,
    updated timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (symbol,timespan,adjusted)
);
CREATE TABLE IF NOT EXISTS tickers (
    symbol text PRIMARY KEY,
    name text NOT NULL,
    type text NOT NULL,
    updated timestamptz NOT NULL DEFAULT now()
);
"""
# Common stock, funds and ADRs before warrants, units, rights and structured products.
COMMON = ["CS", "ETF", "ADRC"]


def record(conn, entries):
    for entry in entries:
        conn.execute(
            """INSERT INTO library(symbol,timespan,adjusted,entry) VALUES(%s,%s,%s,%s)
            ON CONFLICT(symbol,timespan,adjusted) DO UPDATE SET entry=excluded.entry,updated=now()""",
            (entry["symbol"], entry["timespan"], entry["adjusted"], Jsonb(entry)),
        )


def find(conn, symbol, timespan, adjusted):
    row = conn.execute(
        "SELECT entry FROM library WHERE symbol=%s AND timespan=%s AND adjusted=%s",
        (symbol, timespan, adjusted),
    ).fetchone()
    return row and row["entry"]


def listing(conn):
    return [
        {**row["entry"], "name": row["name"], "updated": row["updated"]}
        for row in conn.execute(
            """SELECT entry,library.updated,name FROM library LEFT JOIN tickers USING(symbol)
            ORDER BY symbol,timespan,adjusted DESC"""
        )
    ]


def search(conn, text, limit=12):
    """Exact ticker, then ticker prefix, then company name. Plain text, never a pattern."""
    ready = conn.execute("SELECT EXISTS(SELECT FROM tickers) AS ready").fetchone()["ready"]
    text = " ".join(text.split())
    if not text or not ready:
        return {"ready": ready, "results": []}
    rows = conn.execute(
        """SELECT symbol,name,type FROM tickers
        WHERE starts_with(symbol,upper(%(text)s)) OR strpos(lower(name),lower(%(text)s))>0
        ORDER BY symbol<>upper(%(text)s),
            CASE WHEN starts_with(symbol,upper(%(text)s)) THEN 0
                 WHEN starts_with(lower(name),lower(%(text)s)) THEN 1 ELSE 2 END,
            NOT type=ANY(%(common)s), length(name), symbol
        LIMIT %(limit)s""",
        {"text": text, "common": COMMON, "limit": limit},
    ).fetchall()
    return {"ready": True, "results": rows}


def refresh(key):
    """Replace the ticker list once a day. Keep the previous list if Massive is unavailable."""
    with db.connect() as conn:
        fresh = conn.execute(
            "SELECT coalesce(max(updated)>now()-interval '24 hours',false) AS fresh FROM tickers"
        ).fetchone()["fresh"]
    if fresh:
        return
    found = history.tickers(key)
    if len(found) < 1000:
        raise history.HistoryError("Incomplete ticker list. Keeping the previous one.")
    with db.connect() as conn:
        conn.execute("DELETE FROM tickers")
        with conn.cursor().copy("COPY tickers(symbol,name,type) FROM STDIN") as copy:
            for symbol, (name, kind) in found.items():
                copy.write_row((symbol, name, kind))


def ticker_loop(key):
    if not key:
        return
    healthy = True
    while True:
        try:
            refresh(key)
            healthy = True
        except Exception:  # noqa: BLE001 - search is a convenience and must never stop a paper run
            if healthy:
                healthy = False
                with db.connect() as conn:
                    db.audit(conn, "tickers.unavailable", "Ticker list not refreshed. Retrying.")
        time.sleep(900)
