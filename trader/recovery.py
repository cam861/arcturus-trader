"""Forward simulation only. Never alter raw minutes, qualification or executable quotes."""

import hashlib
import os
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from decimal import InvalidOperation
from statistics import median

from psycopg.types.json import Jsonb

from . import config, db, strategy
from .broker import BrokerError, RequestError, gateway
from .history import NY

VERSION = "ibkr-trades-repair-1"
MIN = timedelta(minutes=1)
SCHEMA = """
CREATE TABLE IF NOT EXISTS forward_repairs(
 mapping text REFERENCES feed_plans, symbol text, at timestamptz,
 received_at timestamptz NOT NULL DEFAULT clock_timestamp(), source text NOT NULL,
 reason text NOT NULL, digest text NOT NULL, factor int NOT NULL,
 op numeric NOT NULL, hi numeric NOT NULL, lo numeric NOT NULL, cl numeric NOT NULL,
 volume numeric NOT NULL, vwap numeric NOT NULL, PRIMARY KEY(mapping,symbol,at));
ALTER TABLE control ADD COLUMN IF NOT EXISTS eligibility jsonb;
"""


def enabled():
    return config.FORWARD and os.getenv("FORWARD_RECOVERY") == "enabled"


def universe(symbols, benchmark):
    return [
        s for s in symbols if s != benchmark and strategy.classify(s) not in (None, "Benchmark")
    ]


def combine(raw, repairs):
    by_time = {r["at"]: r for r in raw}
    for row in repairs:
        if not by_time.get(row["at"], {}).get("complete"):
            by_time[row["at"]] = row
    return [by_time[t] for t in sorted(by_time)]


def gap_reason(rows, opening, count):
    for i in range(count):
        minute = opening + i * MIN
        if i >= len(rows) or rows[i]["at"] != minute or not rows[i]["complete"]:
            return f"Missing or incomplete {minute.astimezone(NY):%H:%M} ET bar"
    return None


def peer_gap_reason(rows, symbol, opening, count):
    sector = strategy.classify(symbol)
    gaps = [
        f"{peer} ({reason})"
        for peer, series in rows.items()
        if peer != symbol
        and strategy.classify(peer) == sector
        and (reason := gap_reason(series, opening, count))
    ]
    return "No usable sector peer" + (" · " + ", ".join(gaps) if gaps else "")


def overlay(conn, mapping, rows, opening, end):
    if not enabled():
        return rows
    fixes = {}
    for r in conn.execute(
        """SELECT symbol, at, op AS open, hi AS high, lo AS low, cl AS close, volume,
         vwap, true AS complete, source, digest, received_at FROM forward_repairs
         WHERE mapping=%s AND at>=%s AND at<%s AND source=%s AND factor IN (1,100)
         AND received_at BETWEEN at + interval '1 minute' AND %s
         AND received_at<=clock_timestamp()""",
        (mapping, opening, end, VERSION, end),
    ):
        fixes.setdefault(r["symbol"], []).append(r)
    return {s: combine(data, fixes.get(s, [])) for s, data in rows.items()}


def checked(bar, opening, end):
    # IB formatDate=2 gives aware 1-minute start timestamps. Never infer or round them.
    t = bar.date
    if (
        not isinstance(t, datetime)
        or t.tzinfo is None
        or t.second
        or t.microsecond
        or not opening <= t < end
    ):
        return None
    try:
        op, hi, lo, cl, volume, vw = (
            D(str(x)) for x in (bar.open, bar.high, bar.low, bar.close, bar.volume, bar.average)
        )
        if not all(x.is_finite() and 0 < x < 10**16 for x in (op, hi, lo, cl, volume, vw)):
            return None
        if not lo <= min(op, cl, vw) <= max(op, cl, vw) <= hi:
            return None
    except (InvalidOperation, ValueError, TypeError):
        return None
    return {
        "at": t,
        "open": op,
        "high": hi,
        "low": lo,
        "close": cl,
        "volume": volume,
        "vwap": vw,
        "complete": True,
    }


def units(raw, bars):
    # Historical TRADES may use different units from the streaming ticker.
    pairs = []
    for row in raw:
        # A stale last invalidates a price, not the separately observed share counter.
        observed = row["volume"] if row["complete"] else row.get("observed")
        if (
            row["at"] in bars
            and observed
            and observed > 0
            and not any(s in (row.get("fault") or "") for s in ("invalid_stream", "volume_"))
        ):
            pairs.append((observed, bars[row["at"]]["volume"]))
    if len(pairs) < 5:
        return None
    a, b = zip(*pairs, strict=True)
    ratio = sum(a) / sum(b)
    typical = median(x / y for x, y in pairs)
    return next(
        (f for f in (1, 100) if D("0.5") <= ratio / f <= D(2) and D("0.33") <= typical / f <= D(3)),
        None,
    )


def persist(conn, mapping, symbol, raw, bars, missing):
    factor = units(raw, bars)
    if factor is None:
        db.audit(conn, "scanner.units", f"{symbol} historical units pending verification.")
        return
    reasons = {r["at"]: r.get("fault") or "incomplete" for r in raw if not r["complete"]}
    for t in sorted(missing.intersection(bars)):
        row = bars[t]
        values = [row[k] for k in ("open", "high", "low", "close", "volume", "vwap")]
        values[4] *= factor
        digest = hashlib.sha256(
            "|".join(map(str, [VERSION, mapping, symbol, t, factor, *values])).encode()
        ).hexdigest()
        conn.execute(
            """INSERT INTO forward_repairs(mapping,symbol,at,source,reason,digest,factor,
          op,hi,lo,cl,volume,vwap) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
          ON CONFLICT DO NOTHING""",
            (mapping, symbol, t, VERSION, reasons.get(t, "missing"), digest, factor, *values),
        )


async def history(session, revision, symbol, conid):
    ticker = session.tickers.get(conid)
    if (
        not ticker
        or not session.ready
        or session is not gateway.session
        or session.revision != revision
        or ticker.contract.symbol != symbol
        or str(ticker.contract.conId) != conid
        or ticker.contract.secType != "STK"
    ):
        return []
    return await session.ib.reqHistoricalDataAsync(
        ticker.contract,
        endDateTime="",
        durationStr="1 D",
        barSizeSetting="1 min",
        whatToShow="TRADES",
        useRTH=True,
        formatDate=2,
        keepUpToDate=False,
        timeout=8,
    )


def repair_once(last):
    from . import feed

    now = datetime.now(UTC)
    day = strategy.session()
    bounds = strategy.hours(day)
    session = gateway.session
    if not session or not session.ready or not bounds or not bounds[0] < now < bounds[1]:
        return
    opening, _ = bounds
    # Do not request the live minute or a minute still draining from the recorder.
    end = (now - timedelta(seconds=4)).replace(second=0, microsecond=0)
    if end <= opening + 5 * MIN:
        return
    revision = session.revision
    benchmark = os.getenv("BENCHMARK", "SPY")
    with db.connect() as conn:
        market = feed.snapshot(conn)
        if market["status"] != "streaming":
            return
        mapping = market["mapping"]
        verified = {q["symbol"]: q["conid"] for q in market["symbols"] if q["realtime"]}
        symbols = universe(verified, benchmark)
        if benchmark in verified:
            symbols.insert(0, benchmark)
        expected = {opening + i * MIN for i in range((end - opening) // MIN)}
        covered = {s: set() for s in symbols}
        for r in conn.execute(
            """SELECT symbol,at FROM feed_minutes WHERE mapping=%s AND complete
            AND at>=%s AND at<%s UNION ALL SELECT symbol,at FROM forward_repairs
            WHERE mapping=%s AND at>=%s AND at<%s""",
            (mapping, opening, end, mapping, opening, end),
        ):
            if r["symbol"] in covered:
                covered[r["symbol"]].add(r["at"])
        pending = [
            s for s in symbols if expected - covered[s] and now.timestamp() - last.get(s, 0) >= 30
        ]
        if not pending:
            return
        symbol = min(pending, key=lambda s: (s != benchmark, last.get(s, 0)))
        raw = feed.bars(conn, symbol, day, mapping)
    last[symbol] = now.timestamp()
    # No DB transaction or scanner thread waits for the socket.
    try:
        result = gateway.call(history(session, revision, symbol, verified[symbol]), timeout=10)
    except (BrokerError, RequestError, TimeoutError, ConnectionError):
        result = []
    if session is not gateway.session or revision != session.revision or not session.ready:
        return
    bars = {r["at"]: r for b in result if (r := checked(b, opening, end))}
    with db.connect() as conn:
        if not conn.execute(
            "SELECT 1 FROM feed_state WHERE mapping=%s AND epoch=%s AND status='streaming'",
            (mapping, session.epoch),
        ).fetchone():
            return
        if not bars:
            last[symbol] += 90
            db.audit(conn, "scanner.history", f"{symbol} TRADES unavailable, repair pending.")
            return
        missing = expected - covered[symbol]
        if not missing.intersection(bars):
            last[symbol] += 90
            return
        persist(conn, mapping, symbol, raw, bars, missing)


def run():
    if enabled():
        last = {}
        while True:
            time.sleep(2.25)
            repair_once(last)


def status(conn, current, banner):
    if not enabled():
        return
    prev = current.get("eligibility") or {}
    if banner and banner["level"] != prev.get("level"):
        db.audit(conn, "scanner." + banner["level"], banner["message"])
    if banner != current.get("eligibility"):
        conn.execute("UPDATE control SET eligibility=%s", (Jsonb(banner) if banner else None,))


def coverage(rows, opening, count, benchmark, fx, now, closing, quotes, missing_history=()):
    if not count or now >= closing - 30 * MIN:
        return None
    valid = {
        s for s, v in rows.items() if len(v) >= count and strategy.continuous(v[:count], opening)
    }
    eligible = universe(rows, benchmark)
    reasons = Counter()
    ready = []
    fresh = 0
    for s in eligible:
        if not fx:
            reasons["FX stale"] += 1
        elif benchmark not in valid:
            reasons[f"{benchmark} gap"] += 1
        elif s in missing_history:
            reasons["baseline missing"] += 1
        elif s not in valid:
            reasons["symbol gap"] += 1
        elif not any(v != s and strategy.classify(v) == strategy.classify(s) for v in valid):
            reasons["peer gap"] += 1
        else:
            ready.append(s)
            if strategy.valid_quote(quotes.get(s), now):
                fresh += 1
    repairs = sum(bool(r.get("source")) for series in rows.values() for r in series[:count])
    level = "unavailable" if not ready or not fresh else "degraded" if reasons else "ready"
    msg = f"Scanner · {len(ready)}/{len(eligible)} with continuous context · {fresh} fresh quotes · {repairs} recovered minutes"
    if reasons:
        msg += " · " + ", ".join(f"{reason} ({n})" for reason, n in reasons.items())
    return {"level": level, "message": msg}
