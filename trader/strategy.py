"""Opening range rules shared by feed qualification and live evaluation."""

import itertools
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from decimal import InvalidOperation
from functools import lru_cache
from statistics import pstdev

from .history import NY, _calendar

VERSION = "orb-1"
CENT = D("0.01")
BPS = D(10000)


def classify(symbol):
    return dict(
        part.split(":", 1) for part in os.getenv("SECTORS", "").split(",") if ":" in part
    ).get(symbol)


@lru_cache(maxsize=20)
def hours(day: date):
    cal = _calendar()
    if not cal.is_session(day.isoformat()):
        return None
    return tuple(
        get(day.isoformat()).to_pydatetime() for get in (cal.session_open, cal.session_close)
    )


def session():
    return datetime.now(NY).date()


def breakout(rows):
    """Only the first qualifying five-minute close can trigger in one session."""
    if len(rows) < 20 or len(rows) % 5 or not all(r.get("complete", True) for r in rows):
        return False
    high = max(D(str(r["high"])) for r in rows[:15])
    return D(str(rows[-1]["close"])) > high and all(
        D(str(r["close"])) <= high for r in rows[19:-1:5]
    )


def continuous(rows, opening):
    return bool(rows) and all(
        r.get("complete", False) and r["at"] == opening + timedelta(minutes=i)
        for i, r in enumerate(rows)
    )


def fx_rate(snapshot):
    """Use fresh TWS account conversion rates, even for currencies without a cash balance."""
    if not snapshot:
        return None
    rates = {c["currency"]: D(c["fx_rate"]) for c in snapshot["cash"] if c["fx_rate"]}
    rates[snapshot["currency"]] = D(1)
    if all(rates.get(c, 0) > 0 for c in ("AUD", "USD")):
        return str(rates["USD"] / rates["AUD"])
    try:
        rate = D(snapshot.get("usd_aud") or "0")
    except (InvalidOperation, TypeError):
        return None
    return str(rate) if rate.is_finite() and rate > 0 else None


def valid_quote(row, now=None):
    if not row or not all(row.get(k) for k in ("realtime", "fresh", "bid", "ask", "at", "conid")):
        return None
    now = now or datetime.now(UTC)
    bid, ask = D(row["bid"]), D(row["ask"])
    at = datetime.fromisoformat(str(row["at"]))
    if not (0 <= (now - at).total_seconds() <= 2 and 0 < bid <= ask):
        return None
    return {
        "ask": str(ask),
        "bid": str(bid),
        "quoted_at": at.isoformat(),
        "conid": str(row["conid"]),
    }


def change(rows):
    return (
        (D(rows[-1]["close"]) / D(rows[0]["open"]) - 1) * BPS if rows and rows[0]["open"] else None
    )


def features(symbol, rows, quote, prior, market, sector):
    volume = sum(D(r["volume"]) for r in rows)
    typical = prior.get("volume")
    rv = volume / D(typical) if typical and D(typical) > 0 else None
    vwap = None
    if volume and all(r["vwap"] is not None or not r["volume"] for r in rows):
        vwap = sum(D(r["vwap"] or 0) * D(r["volume"]) for r in rows) / volume
    last = D(rows[-1]["close"])
    entry = D(quote["ask"]) if quote else None
    spread = (entry - D(quote["bid"])) * BPS / entry if entry else None
    stop = min(D(r["low"]) for r in rows[:15]).quantize(CENT) if len(rows) >= 15 else None
    target = (
        (entry + 2 * (entry - stop)).quantize(CENT) if stop and entry and stop < entry else None
    )
    distance = (last / vwap - 1) * BPS if vwap else None
    prices = [D(r["close"]) for r in rows]
    volatility = (
        pstdev([(b / a - 1) * BPS for a, b in itertools.pairwise(prices) if a])
        if len(prices) > 1
        else None
    )
    score = (
        rv * 100 - spread + (sector or 0) / 10 if rv is not None and spread is not None else None
    )

    def metric(x):
        return str(x.quantize(D("0.0001"))) if x is not None else None

    return {
        "symbol": symbol,
        "sector": classify(symbol),
        "samples": prior.get("samples", 0),
        "dates": [str(d) for d in prior.get("dates", [])],
        "relative_volume": metric(rv),
        "vwap": metric(vwap),
        "vwap_distance_bps": metric(distance),
        "volatility_bps": metric(volatility),
        "spread_bps": metric(spread),
        "market_bps": metric(market),
        "sector_bps": metric(sector),
        "high": str(max(D(r["high"]) for r in rows[:15])),
        "close": str(last),
        "entry": str(entry) if entry else None,
        "stop": str(stop) if stop else None,
        "target": str(target) if target else None,
        "score": metric(score),
    }


def filters(evidence):
    failures = []
    for field, minimum, reason in [
        ("samples", 5, "Need five prior sessions"),
        ("relative_volume", 1, "Relative volume below 1×"),
        ("vwap_distance_bps", 0, "Close below VWAP"),
        ("market_bps", 0, "Benchmark is negative"),
        ("sector_bps", 0, "Sector is negative"),
    ]:
        if evidence.get(field) is None:
            failures.append(f"Missing {field.replace('_', ' ')}")
        elif D(evidence[field]) < minimum:
            failures.append(reason)
    if evidence.get("spread_bps") is None or D(evidence["spread_bps"]) > 15:
        failures.append("Spread unavailable or over 15 bps")
    return failures
