"""Durable operator watchlist. Only the worker resolves US stock contracts at IBKR."""

import re
import time

from . import broker, config, db, paper

SYMBOL = r"[A-Z][A-Z0-9]{0,9}(?:[.-][A-Z0-9]{1,5})?"
LIMIT = 85

SCHEMA = """
ALTER TABLE control ADD COLUMN IF NOT EXISTS watch_revision bigint NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS watchlist (
    symbol text PRIMARY KEY,
    conid text UNIQUE,
    ordinal bigserial UNIQUE NOT NULL,
    archived boolean NOT NULL DEFAULT false,
    error text
);
"""


def seed(conn, contracts):
    # Archived rows remain in the table even if the operator archives the entire list.
    db.control(conn, lock=True)
    if not conn.execute("SELECT 1 FROM watchlist LIMIT 1").fetchone():
        for symbol, conid in contracts.items():
            conn.execute("INSERT INTO watchlist(symbol,conid) VALUES(%s,%s)", (symbol, conid))


def listing(conn):
    return conn.execute("""
        SELECT w.symbol, w.conid, w.archived, w.error, t.name
        FROM watchlist w LEFT JOIN tickers t USING(symbol) ORDER BY w.ordinal
    """).fetchall()


def active(conn):
    return {
        r["symbol"]: r["conid"]
        for r in conn.execute("""
            SELECT symbol,conid FROM watchlist
            WHERE NOT archived AND conid IS NOT NULL ORDER BY ordinal
        """)
    }


def _changed(conn):
    conn.execute("UPDATE control SET watch_revision=watch_revision+1, scanner='[]', scan_at=NULL")


def edit(conn, symbol, archive):
    """The caller holds the same control lock as operator start and broker commands."""
    if not paper.can_disconnect(conn):
        raise ValueError("Stop the paper run and resolve strategy exposure before editing.")
    row = conn.execute("SELECT * FROM watchlist WHERE symbol=%s", (symbol,)).fetchone()
    if archive:
        if not row or row["archived"]:
            raise ValueError("This ticker is not active.")
        if not row["conid"]:
            # A failed or cancelled lookup has no contract or history.
            conn.execute("DELETE FROM watchlist WHERE symbol=%s", (symbol,))
            return f"Cancelled lookup for {symbol}."
        conn.execute("UPDATE watchlist SET archived=true WHERE symbol=%s", (symbol,))
        _changed(conn)
        return f"Archived {symbol}. Recordings retained."
    if row and not row["archived"] and not row["error"]:
        raise ValueError("This ticker is already on the watchlist.")
    count = conn.execute("SELECT count(*) AS n FROM watchlist WHERE NOT archived").fetchone()["n"]
    if count >= LIMIT and not (row and row["error"]):
        raise ValueError(f"Archive a symbol first. The limit is {LIMIT} active symbols.")
    if row and row["archived"]:
        conn.execute("UPDATE watchlist SET archived=false WHERE symbol=%s", (symbol,))
        _changed(conn)
        return f"Restored {symbol} to the watchlist."
    conn.execute(
        """INSERT INTO watchlist(symbol) VALUES(%s)
        ON CONFLICT(symbol) DO UPDATE SET error=NULL""",
        (symbol,),
    )
    return f"Requested IBKR verification for {symbol}."


def resolve(symbol):
    """Never trust a user-supplied contract ID, ambiguous symbol or foreign listing."""
    if not re.fullmatch(SYMBOL, symbol):
        raise ValueError
    gateway = broker._Gateway(config.GATEWAY, "", config.PIN)
    gateway.routes["stocks"] = "trsrv/stocks?symbols=" + symbol
    listings = gateway.read("stocks").get(symbol, [])
    matches = [
        str(c["conid"])
        for stock in listings
        if stock.get("assetClass") == "STK"
        for c in stock["contracts"]
        if c.get("isUS") is True
    ]
    if len(matches) != 1 or not re.fullmatch(r"[1-9][0-9]{0,11}", matches[0]):
        raise ValueError
    conid = matches[0]
    gateway.routes["contract"] = f"iserver/contract/{conid}/info"
    info = gateway.read("contract")
    if info.get("symbol") != symbol or info.get("currency") != "USD":
        raise ValueError
    return conid


def resolve_pending():
    """Keep network I/O off the subscription loop and outside database transactions."""
    with db.connect() as conn:
        conn.autocommit = True
        while True:
            time.sleep(1)
            resolve_next(conn)


def resolve_next(conn):
    row = conn.execute("""
        SELECT symbol,ordinal FROM watchlist
        WHERE conid IS NULL AND error IS NULL AND NOT archived ORDER BY ordinal LIMIT 1
    """).fetchone()
    if (
        not row
        or db.control(conn)["broker_status"] != "connected"
        or not paper.can_disconnect(conn)
    ):
        return
    symbol = row["symbol"]
    conid = error = None
    try:
        conid = resolve(symbol)
    except (ValueError, KeyError, TypeError, AttributeError):
        error = "No unique US stock or ETF matched this ticker."
    except Exception:  # noqa: BLE001 - never expose gateway responses
        error = "Could not verify with IBKR. Check the connection and retry."
    with conn.transaction():
        current = db.control(conn, lock=True)
        if current["broker_status"] != "connected" or not paper.can_disconnect(conn):
            return
        if conid and conn.execute("SELECT 1 FROM watchlist WHERE conid=%s", (conid,)).fetchone():
            conid, error = None, "This IBKR contract is already listed."
        # Cancel and re-add gives the ticker a new ordinal. Discard the old reply.
        if conn.execute(
            """UPDATE watchlist SET conid=%s,error=%s WHERE ordinal=%s AND conid IS NULL""",
            (conid, error, row["ordinal"]),
        ).rowcount:
            if conid:
                _changed(conn)
            db.audit(conn, "watchlist.lookup", f"{symbol} · {error or 'IBKR contract verified.'}")
