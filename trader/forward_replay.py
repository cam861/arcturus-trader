"""Read-only counterfactual. Never submit an order, invoke a model, or write a journal row."""

import hashlib
import io
import json
import os
from bisect import bisect_right
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from operator import itemgetter
from statistics import mean

import httpx
import pyarrow.parquet as pq

from . import config, db, feed, feed_stream, history, qualification, recovery, risk, strategy
from .storage import PREFIX, Store

MIN = timedelta(minutes=1)
HALF = timedelta(milliseconds=500)


def asof(rows, now):
    index = bisect_right(rows, now, key=itemgetter(0)) - 1
    return rows[index] if index >= 0 else None


def rate_at(rates, now):
    r = asof(rates, now)
    if r and r[2] and timedelta(0) <= now - r[1] <= timedelta(seconds=35):
        return D(r[2])
    return None


def quote_at(tape, s, now):
    r = asof(tape[s], now)
    if not r or not r[1]:
        return None
    return strategy.valid_quote(
        {
            "realtime": True,
            "fresh": True,
            "conid": r[4],
            "at": r[1].isoformat(),
            "bid": r[2],
            "ask": r[3],
        },
        now,
    )


def candidates(rows, tape, opening, cutoff, closing, baseline, fx, benchmark="SPY", phase=4):
    signals = []
    gaps = {}
    for s in recovery.universe(rows, benchmark):
        for count in range(20, (min(cutoff, closing - 30 * MIN) - opening) // MIN + 1, 5):
            end = opening + count * MIN
            sample = rows[s][:count]
            if len(sample) != count or not strategy.continuous(sample, opening):
                gaps[s] = next(
                    (
                        i
                        for i in range(count)
                        if i >= len(sample)
                        or not sample[i]["complete"]
                        or sample[i]["at"] != opening + i * MIN
                    ),
                    count,
                )
                break
            if not strategy.breakout(sample):
                continue
            moves = {
                k: strategy.change(v[:count])
                for k, v in rows.items()
                if len(v) >= count and strategy.continuous(v[:count], opening)
            }
            peers = [
                x
                for k, x in moves.items()
                if k != s and strategy.classify(k) == strategy.classify(s)
            ]
            prior = baseline(s, count)
            price = rate = None
            for delay in range(phase, 45, 4):
                now = end + timedelta(seconds=delay)
                if now > cutoff:
                    break
                q = quote_at(tape, s, now)
                rate = fx(now)
                if q and datetime.fromisoformat(q["quoted_at"]) >= end and rate:
                    price = q
                    break
            ev = strategy.features(
                s, sample, price, prior, moves.get(benchmark), mean(peers) if peers else None
            )
            blockers = strategy.filters(ev)
            if not rate:
                blockers.append("FX unavailable")
            if not price:
                blockers.append("No fresh post-close quote and FX")
            elif not ev["target"] or D(price["bid"]) <= D(ev["stop"]):
                blockers.append("Invalid stop")
            if now >= closing - 30 * MIN:
                blockers.append("Entry window closed")
            signals.append(
                {
                    "symbol": s,
                    "time_et": end.astimezone(history.NY).strftime("%H:%M"),
                    "now": now,
                    "expiry": end + timedelta(seconds=45),
                    "quote": price,
                    "blockers": blockers,
                    "ai_eligible": not blockers,
                    "evidence": ev,
                }
            )
            break
    signals.sort(key=lambda e: (e["now"], -D(e["evidence"]["score"] or "-Infinity")))
    return signals, gaps


def portfolio(signals, tape, fx, cutoff, closing):
    """Fresh A$5k forward book. Same-day equity, exposure, costs and minimum-share override."""
    pending = [x for x in signals if x["ai_eligible"]]
    positions = []
    realized = loss = D(0)

    def size(order, ask, rate):
        active = [x for x in positions if x.get("entry")]
        equity = (
            risk.ALLOCATION
            + realized
            + sum((x["mark"] * rate - x["entry"] * x["entry_fx"]) * x["quantity"] for x in active)
        )
        gross = sum(x["mark"] * rate * x["quantity"] for x in active)
        sector = sum(
            x["mark"] * rate * x["quantity"]
            for x in active
            if x["evidence"]["sector"] == order["evidence"]["sector"]
        )
        cap = risk.Capacity(
            equity,
            equity - gross,
            risk.ALLOCATION,
            risk.ALLOCATION,
            loss,
            loss,
            sum(x["risk"] for x in active),
            gross,
            sector,
            len(active),
        )
        return risk.size(cap, ask, D(order["evidence"]["stop"]), rate, forward=True)

    if not pending:
        return
    now = pending[0]["now"]
    while now <= cutoff and now < closing and (pending or positions):
        rate = fx(now)
        for x in positions.copy():
            if not x.get("entry") and now >= x["expiry"]:
                x["status"] = "expired"
                positions.remove(x)
                continue
            q = quote_at(tape, x["symbol"], now)
            if not q or not rate:
                continue
            t = datetime.fromisoformat(q["quoted_at"])
            if t <= x.get("marked_at", x["now"]):
                continue
            bid, ask = D(q["bid"]), D(q["ask"])
            stop, target = D(x["evidence"]["stop"]), D(x["evidence"]["target"])
            if not x.get("entry"):
                try:
                    if not stop < bid <= ask < target or now >= closing - 30 * MIN:
                        raise risk.PaperError("Outside entry window")
                    plan = size(x, ask, rate)
                    x.update(
                        status="open",
                        quantity=plan["quantity"],
                        risk=D(plan["risk_aud"]),
                        entry=ask,
                        entry_fx=rate,
                        entry_at=t,
                        mark=bid,
                        marked_at=t,
                    )
                except risk.PaperError as exc:
                    x["status"] = str(exc)
                    positions.remove(x)
                continue
            x.update(mark=bid, marked_at=t)
            if bid <= stop or bid >= target or now >= closing - 10 * MIN:
                net = (bid * rate - x["entry"] * x["entry_fx"]) * x[
                    "quantity"
                ] - risk.ROUND_TRIP_USD * (rate + x["entry_fx"]) / 2
                realized += net
                loss += max(0, -net)
                x.update(status="closed", exit=bid, exit_at=t, net_aud=net)
                positions.remove(x)
        while pending and pending[0]["now"] <= now:
            x = pending.pop(0)
            try:
                candidate = {**x["quote"], **x["evidence"], "expires_at": x["expiry"].isoformat()}
                risk.check_quote(candidate, now)
                size(x, D(x["quote"]["ask"]), rate)
                x["status"] = "waiting"
                positions.append(x)
            except risk.PaperError as exc:
                x["status"] = str(exc)
        now += HALF


def replay(rows, tape, opening, cutoff, closing, baseline, fx, benchmark="SPY", phase=4):
    signals, gaps = candidates(rows, tape, opening, cutoff, closing, baseline, fx, benchmark, phase)
    portfolio(signals, tape, fx, cutoff, closing)
    return {
        "through": cutoff,
        "blocked_from_minute": gaps,
        "signals": signals,
        "book_b": [s["symbol"] for s in signals if s.get("entry")],
        "ai_queue": [s["symbol"] for s in signals if s["ai_eligible"]],
    }


def archive(day, mapping, contracts, opening, closing):
    store = Store()
    tape = defaultdict(list)
    books = {s: feed_stream.Book(s, c, 1) for s, c in contracts.items()}
    prefix = f"market-data/ibkr/tws/date={day}/"
    batches = defaultdict(list)
    for obj in store._objects(prefix):
        key = obj["Key"].removeprefix(PREFIX)
        if not key.endswith(".parquet"):
            continue
        digest = key.rsplit("/", 1)[-1].removesuffix(".parquet")
        if not history.DIGEST.fullmatch(digest):
            raise ValueError("Invalid archive key")
        meta = json.loads(store.read(f"manifests/ibkr/{digest}.json", 65536))
        if meta["mapping"] == mapping:
            if meta["key"] != key or meta["sha256"] != digest:
                raise ValueError("Invalid recording manifest")
            batches[datetime.fromisoformat(meta["minute"])].append((key, digest))
    for stamp in sorted(batches):
        events = []
        for key, digest in batches[stamp]:
            data = store.read(key, feed.MAX_ARCHIVE)
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("Recording checksum mismatch")
            table = pq.ParquetFile(io.BytesIO(data)).read(columns=["event"])
            if table.schema.metadata[b"mapping"].decode() != mapping:
                raise ValueError("Wrong recording cohort")
            events.extend(json.loads(p) for p in table["event"].to_pylist())
        for v in sorted(events, key=itemgetter("received")):
            s = v["symbol"]
            if s not in books:
                continue
            book = books[s]
            at = datetime.fromisoformat(v["at"])
            received = datetime.fromisoformat(v["received"])
            if not stamp <= at < stamp + MIN or not opening <= at < closing:
                raise ValueError("Unexpected recording timestamp")
            book.update(
                {
                    **v["fields"],
                    "symbol": s,
                    "conid": v["conid"],
                    "mode": v["availability"],
                    "at": at,
                },
                received,
                (opening, closing),
            )
            if book.at is None or any(k in v["fields"] for k in ("bid", "ask", "last")):
                q = book.quote()
                qt = datetime.fromisoformat(q["at"]) if q["at"] and q["realtime"] else None
                tape[s].append((received, qt, q["bid"], q["ask"], v["conid"]))
    if not batches or not all(tape[s] for s in contracts):
        raise ValueError("Missing paper recordings")
    return tape, len(batches)


def report(day):
    opening, closing = qualification.window(day)
    if not config.FORWARD or config.LIVE or datetime.now(UTC) < closing + timedelta(minutes=17):
        raise ValueError("Requires a completed session and the paper simulation.")
    with db.connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        plan = conn.execute(
            """SELECT mapping,definition FROM experiment_days JOIN feed_plans
            USING(mapping) WHERE session=%s""",
            (day,),
        ).fetchone()
        definition = plan["definition"]
        if (
            definition["profile"] != "paper"
            or definition["store"] != Store().identity
            or definition["account"] != db.control(conn)["account_digest"]
        ):
            raise ValueError("Paper cohort mismatch")
        os.environ["SECTORS"] = definition["sectors"]
        benchmark = definition["benchmark"]
        names = recovery.universe(definition["contracts"], benchmark) + [benchmark]
        contracts = {s: definition["contracts"][s] for s in names}
        raw = {s: feed.bars(conn, s, day, plan["mapping"]) for s in names}
        rates = [
            (
                r["at"],
                datetime.fromisoformat(r["snapshot"]["synced_at"]),
                strategy.fx_rate(r["snapshot"]),
            )
            for r in conn.execute(
                """SELECT at,snapshot FROM observations WHERE account_digest=%s
            AND at BETWEEN %s AND %s ORDER BY at""",
                (definition["account"], opening - MIN, closing),
            )
        ]
    tape, count = archive(day, plan["mapping"], contracts, opening, closing)
    rows = {}
    with httpx.Client(
        headers={"Authorization": f"Bearer {config.secret('massive_key').strip()}"},
        timeout=30,
        follow_redirects=False,
    ) as client:
        for s in names:
            dates = [day.isoformat()]
            result = history._get(client, s, "minute", False, dates)
            data = history._bars(result, s, "minute", dates)[dates[0]]
            replace = [
                {**r, "at": r["event_time"], "complete": True, "source": "Massive"}
                for r in data
                if r["vwap"] and r["volume"] > 0
            ]
            rows[s] = recovery.combine(raw[s], replace)
    result = replay(
        rows,
        tape,
        opening,
        closing,
        closing,
        lambda s, n: qualification.baseline(s, day, n),
        lambda t: rate_at(rates, t),
        benchmark,
    )
    return {
        **result,
        "recorded_minutes": count,
        "expected_minutes": (closing - opening) // MIN,
        "repair_source": "Massive unadjusted, assumed available at minute close",
        "fx_snapshots": len(rates),
        "virtual_start_aud": str(risk.ALLOCATION),
    }


if __name__ == "__main__":
    import sys

    print(json.dumps(report(date.fromisoformat(sys.argv[1])), default=str))
