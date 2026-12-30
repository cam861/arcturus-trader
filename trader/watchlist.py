"""Durable operator watchlist. Only the worker resolves US stock contracts at IBKR."""

import re
import time
from datetime import datetime, timedelta

import httpx
from psycopg.types.json import Jsonb

from . import broker, db, history, paper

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
ALTER TABLE watchlist ADD COLUMN IF NOT EXISTS profile jsonb NOT NULL DEFAULT '{}';
ALTER TABLE watchlist ADD COLUMN IF NOT EXISTS reference_data jsonb;
ALTER TABLE watchlist ADD COLUMN IF NOT EXISTS retry_at timestamptz;
"""


def seed(conn, contracts):
    # Archived rows remain in the table even if the operator archives the entire list.
    db.control(conn, lock=True)
    if not conn.execute("SELECT 1 FROM watchlist LIMIT 1").fetchone():
        for symbol, conid in contracts.items():
            conn.execute("INSERT INTO watchlist(symbol,conid) VALUES(%s,%s)", (symbol, conid))


def listing(conn):
    return conn.execute("""
        SELECT w.symbol, w.conid, w.archived, w.error,
               coalesce(nullif(t.name,''),w.profile->>'name') AS name,
               w.profile->>'exchange' AS exchange, w.profile->>'sector' AS sector,
               coalesce(w.profile->>'industry',w.reference_data->>'industry') AS industry,
               w.reference_data
        FROM watchlist w LEFT JOIN tickers t USING(symbol) ORDER BY w.ordinal
    """).fetchall()


def save_profile(conn, symbol, conid, profile):
    """Also fill in seeded or pre-migration contracts on their normal subscription."""
    fields = {k: v for k, v in profile.items() if v}
    conn.execute(
        """UPDATE watchlist SET profile=profile || %s
           WHERE symbol=%s AND conid=%s AND NOT archived""",
        (Jsonb(fields), symbol, conid),
    )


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
    session = broker.gateway.session
    if not row or not session or not session.ready or not paper.can_disconnect(conn):
        return
    state = db.control(conn)
    if state["broker_status"] != "connected" or state["epoch"] != session.epoch:
        return
    revision = session.revision
    symbol = row["symbol"]
    conid = error = None
    try:
        if not re.fullmatch(SYMBOL, symbol):
            raise broker.InvalidContract
        conid, profile = broker.gateway.call(session.resolve(symbol))
    except broker.InvalidContract:
        error = "No unique US stock or ETF matched this ticker."
    except Exception:  # noqa: BLE001 - never expose gateway responses
        error = "Could not verify with IBKR. Check the connection and retry."
    with conn.transaction():
        current = db.control(conn, lock=True)
        if (
            current["broker_status"] != "connected"
            or current["epoch"] != session.epoch
            or session is not broker.gateway.session
            or not session.ready
            or session.revision != revision
            or not paper.can_disconnect(conn)
        ):
            return
        if conid and conn.execute("SELECT 1 FROM watchlist WHERE conid=%s", (conid,)).fetchone():
            conid, error = None, "This IBKR contract is already listed."
        # Cancel and re-add gives the ticker a new ordinal. Discard the old reply.
        if conn.execute(
            """UPDATE watchlist SET conid=%s,error=%s WHERE ordinal=%s AND conid IS NULL""",
            (conid, error, row["ordinal"]),
        ).rowcount:
            if conid:
                save_profile(conn, symbol, conid, profile)
                _changed(conn)
            db.audit(conn, "watchlist.lookup", f"{symbol} · {error or 'IBKR contract verified.'}")


def _overview(client, symbol):
    response = client.get(f"{history.API}/v3/reference/tickers/{symbol}")
    response.raise_for_status()
    item = response.json()["results"]
    if item["ticker"] != symbol or item["market"] != "stocks":
        raise history.HistoryError("Unexpected ticker overview.")
    cap = item.get("market_cap")
    industry = item.get("sic_description")
    return {
        "market_cap": cap if type(cap) in (int, float) and 0 < cap < 1e18 else None,
        "industry": industry[:200] if isinstance(industry, str) else None,
    }


def _daily(client, symbol, session):
    start = session - timedelta(weeks=52) + timedelta(days=1)
    days = history._sessions(start, session)
    results = history._get(client, symbol, "day", True, days)
    bars = history._bars(results, symbol, "day", days)
    rows = [daily[0] for daily in bars.values() if daily]
    if not rows:
        return {}
    data = {
        "high_52w": str(max(row["high"] for row in rows)),
        "low_52w": str(min(row["low"] for row in rows)),
    }
    if previous := bars[session.isoformat()]:
        data["previous"] = {
            k: str(previous[0][k]) for k in ("open", "high", "low", "close", "volume")
        }
    return data


def refresh_next(conn, client, today):
    """Cache one display snapshot per previous New York session, newest additions first."""
    session = (
        history._calendar().date_to_session(today - timedelta(days=1), direction="previous").date()
    )
    row = conn.execute(
        """SELECT ordinal,symbol,reference_data FROM watchlist
           WHERE NOT archived AND conid IS NOT NULL
           AND (reference_data->>'session' IS DISTINCT FROM %s OR retry_at <= now())
           ORDER BY reference_data IS NULL DESC, ordinal DESC LIMIT 1""",
        (session.isoformat(),),
    ).fetchone()
    if not row:
        return False
    data = row["reference_data"] or {}
    if data.get("session") != session.isoformat():
        data = {"session": session.isoformat()}
    # A denied overview must not suppress bars, or vice versa. Only retry missing parts.
    retry = False
    if "market_cap" not in data:
        try:
            data.update(_overview(client, row["symbol"]))
        except Exception:  # noqa: BLE001 - provider errors must not stop the paper worker
            retry = True
    if "previous" not in data:
        try:
            data.update(_daily(client, row["symbol"], session))
        except Exception:  # noqa: BLE001 - keep independent reference fields on failure
            retry = True
    data["retrying"] = retry or "previous" not in data
    conn.execute(
        """UPDATE watchlist SET reference_data=%s,
               retry_at=CASE WHEN %s THEN now()+interval '1 hour' END
           WHERE ordinal=%s AND NOT archived""",
        (Jsonb(data), data["retrying"], row["ordinal"]),
    )
    return True


def refresh_loop(key):
    if not key:
        return
    with (
        db.connect() as conn,
        httpx.Client(
            headers={"Authorization": f"Bearer {key.strip()}"}, timeout=15, follow_redirects=False
        ) as client,
    ):
        conn.autocommit = True
        while True:
            fetched = refresh_next(conn, client, datetime.now(history.NY).date())
            time.sleep(30 if fetched else 3)
