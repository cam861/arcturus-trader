"""Pinned historical features and IBKR/Massive observation compatibility."""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from math import ceil

from . import history
from .storage import HistoryError, Store

REQUIRED = 20
THRESHOLDS = {
    "close_bps": 2,
    "vwap_bps": 5,
    "volume_pct": 5,
    "signal_pct": 98,
    "missing_pct": 0.1,
}
REFERENCE = {
    "provider": "massive",
    "schema": history.SCHEMA,
    "symbol": "",
    "timespan": "minute",
    "adjusted": False,
    "calendar": "XNYS",
    "volume_unit": "shares",
    "session_filter": "regular",
}


@lru_cache(maxsize=128)
def window(session: date):
    calendar = history._calendar()
    day = session.isoformat()
    if not calendar.is_session(day):
        return None
    return (calendar.session_open(day).to_pydatetime(), calendar.session_close(day).to_pydatetime())


def cohort(start: date) -> list[str]:
    """Freeze the first twenty full sessions. Never substitute later successes."""
    dates = history._sessions(start, start + timedelta(days=60))
    full = []
    for day in dates:
        opened, closed = window(date.fromisoformat(day))
        if closed - opened == timedelta(minutes=390):
            full.append(day)
            if len(full) == REQUIRED:
                return full
    raise HistoryError("Unable to freeze a full qualification calendar.")


def reference(store: Store, symbol: str, session: date):
    dataset = {**REFERENCE, "symbol": symbol}
    day = session.isoformat()
    entry = json.loads(store.read(history._coverage(dataset, day), history.MAX_MANIFEST))
    if entry["date"] != day:
        raise HistoryError("Wrong reference session.")
    data = history._load(store, dataset, entry).to_pylist()
    return entry["sha256"], [{**row, "at": row["event_time"]} for row in data]


def contiguous(rows, opened, minutes: int) -> bool:
    return len(rows) == minutes and all(
        row["at"] == opened + timedelta(minutes=i) and row.get("complete", True)
        for i, row in enumerate(rows)
    )


@lru_cache(maxsize=1800)
def _volume_curve(store_identity, symbol, session, revision, stamp):
    """Cache only verified volume prefixes. A changed object invalidates the key."""
    digest, rows = reference(Store(), symbol, session)
    if digest != revision:
        raise HistoryError("Reference revision changed during baseline read.")
    opened, _ = window(session)
    cumulative = Decimal(0)
    totals = []
    for index, row in enumerate(rows):
        if row["at"] != opened + timedelta(minutes=index):
            break
        cumulative += row["volume"]
        totals.append(cumulative)
    return tuple(totals)


def baseline(symbol: str, session: date, minutes: int) -> dict:
    """Use only the prior 20 sessions. A missing session cannot advance the window."""
    volumes = []
    dates = []
    revisions = []
    if not 1 <= minutes <= 390:
        raise ValueError("Invalid regular session offset")
    try:
        store = Store()
        prior = history._sessions(session - timedelta(days=50), session - timedelta(days=1))
        for day in prior[-20:]:
            when = date.fromisoformat(day)
            try:
                dataset = {**REFERENCE, "symbol": symbol}
                entry = json.loads(
                    store.read(history._coverage(dataset, day), history.MAX_MANIFEST)
                )
                digest = entry["sha256"]
                if not history.DIGEST.fullmatch(digest) or entry["date"] != day:
                    raise HistoryError("Invalid historical revision.")
                stamp = store.stamp(history._part("minute", day, digest))
                curve = _volume_curve(
                    store.identity,
                    symbol,
                    when,
                    digest,
                    stamp,
                )
            except FileNotFoundError:
                continue
            if len(curve) >= minutes:
                dates.append(day)
                revisions.append(digest)
                volumes.append(curve[minutes - 1])
    except (HistoryError, OSError, KeyError, ValueError, TypeError):
        return {"samples": 0, "dates": [], "volume": None, "revisions": []}
    return {
        "samples": len(volumes),
        "dates": dates,
        "revisions": revisions,
        "volume": sum(volumes) / len(volumes) if volumes else None,
    }


def blank(reason: str) -> dict:
    return {
        "status": "Inconclusive",
        "reason": reason,
        "sessions": 0,
        "required": REQUIRED,
        "days": [],
        "signals": 0,
        "matched": 0,
        "expected": 0,
        "observed": 0,
        "thresholds": THRESHOLDS,
        **dict.fromkeys(THRESHOLDS),
    }


def _p95(values):
    return float(sorted(values)[ceil(0.95 * len(values)) - 1]) if values else None


def _delta(actual, ref):
    return (actual - ref) * 10000 / ref


def _signals(rows, opened):
    from .strategy import breakout

    signals = set()
    for end in range(20, len(rows) + 1, 5):
        if not contiguous(rows[:end], opened, end):
            break
        if breakout(rows[:end]):
            signals.add(rows[end - 1]["at"].isoformat())
            break
    return signals


def _paired(rows, signals, closed):
    """One share, next minute open to last regular close. Reference diagnostic only."""
    if not signals:
        return {"net": "0", "drawdown": "0", "turnover": "0", "slippage": "0"}
    after = [r for r in rows if r["at"].isoformat() > min(signals)]
    minute = timedelta(minutes=1)
    if (
        not after
        or after[0]["at"] != datetime.fromisoformat(min(signals)) + minute
        or after[-1]["at"] != closed - minute
        or not all(r.get("complete", True) for r in (after[0], after[-1]))
    ):
        return None
    entry, exit_price = after[0]["open"], after[-1]["close"]
    high, dd = entry, Decimal(0)
    for row in after:
        dd = max(dd, high - row["close"])
        high = max(high, row["close"])
    # Both arms use the same reference prices and one basis point per side.
    turnover = entry + exit_price
    slippage = turnover / 10000
    return {
        "net": str(exit_price - entry - slippage),
        "drawdown": str(dd),
        "turnover": str(turnover),
        "slippage": str(slippage),
    }


def compare(symbol: str, session: date, live: list, ref: list, revision: str):
    """Return signed errors alongside per-symbol diagnostics. Do not fill missing minutes."""
    opened, closed = window(session)
    observed = {row["at"]: row for row in live if row["complete"]}
    matched = 0
    close, vwap = [], []
    lv = rv = ln = rn = Decimal(0)
    valid = True
    for expected in ref:
        if expected["close"] <= 0 or not expected.get("vwap") or expected["vwap"] <= 0:
            valid = False
            continue
        # A live gap must not silently remove that minute from the reference VWAP.
        rv += expected["volume"]
        rn += expected["volume"] * expected["vwap"]
        actual = observed.get(expected["at"])
        if not actual:
            continue
        matched += 1
        close.append(_delta(actual["close"], expected["close"]))
        if not actual.get("vwap") or actual["vwap"] <= 0:
            valid = False
            continue
        lv += actual["volume"]
        ln += actual["volume"] * actual["vwap"]
        if lv > 0 and rn > 0:
            vwap.append(_delta(ln / lv, rn / rv))
        else:
            valid = False
    total = sum(r["volume"] for r in ref)
    volume = (_delta(sum(r["volume"] for r in live), total) / 100) if total > 0 else None
    left, right = _signals(live, opened), _signals(ref, opened)
    day = {
        "symbol": symbol,
        "date": session.isoformat(),
        "revision": revision,
        "expected": len(ref),
        "observed": matched,
        "signals": len(left | right),
        "matched": len(left & right),
        "divergent": sorted(left ^ right),
        "live_signals": sorted(left),
        "reference_signals": sorted(right),
        "missing_minutes": [r["at"].isoformat() for r in ref if r["at"] not in observed],
        "close_bps": _p95([abs(v) for v in close]),
        "vwap_bps": _p95([abs(v) for v in vwap]),
        "volume_pct": float(volume) if volume is not None else None,
        "worst_close_bps": float(max(close, key=abs)) if close else None,
        "worst_vwap_bps": float(max(vwap, key=abs)) if vwap else None,
        "common_fills": {
            "live": _paired(ref, left, closed),
            "reference": _paired(ref, right, closed),
        },
        "observed_fills": _paired(live, left, closed),
        "valid": valid and total > 0 and contiguous(ref, opened, 390),
    }
    return day, close, vwap


def summarize(days, closes, vwaps, elapsed, count, issues):
    result = blank("Waiting for twenty full sessions, verified recordings and triggered signals.")
    volumes = [abs(d["volume_pct"]) for d in days if d["volume_pct"] is not None]
    result.update(
        days=days,
        sessions=elapsed,
        close_bps=_p95([abs(v) for v in closes]),
        vwap_bps=_p95([abs(v) for v in vwaps]),
        volume_pct=_p95(volumes),
        issues=sorted(issues),
    )
    for field in ["observed", "expected", "signals", "matched"]:
        result[field] = sum(d[field] for d in days)
    if result["signals"]:
        result["signal_pct"] = 100 * result["matched"] / result["signals"]
    if result["expected"]:
        result["missing_pct"] = 100 * (result["expected"] - result["observed"]) / result["expected"]
    if (
        issues
        or elapsed < REQUIRED
        or count == 0
        or len(days) != elapsed * count
        or any(result[k] is None for k in THRESHOLDS)
        or not all(d["valid"] for d in days)
    ):
        if issues:
            result["reason"] = " · ".join(sorted(issues))
        return result
    failures = [
        key for key in ["close_bps", "vwap_bps", "volume_pct"] if result[key] > THRESHOLDS[key]
    ]
    if result["signal_pct"] < THRESHOLDS["signal_pct"]:
        failures.append("signal agreement")
    if result["missing_pct"] >= THRESHOLDS["missing_pct"]:
        failures.append("missing bars")
    if failures:
        result.update(status="Fail", reason="Outside threshold: " + ", ".join(failures))
    elif any(d["divergent"] or d["observed_fills"] is None for d in days):
        result.update(reason="Review unmatched entries or missing fill evidence.")
    else:
        result.update(
            status="Pass", reason="Measured thresholds met. Separate paper review required."
        )
    return result
