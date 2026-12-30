"""TWS subscription supervisor, recording and frozen observation evidence."""

import hashlib
import io
import json
import os
import re
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from queue import Empty, Full, Queue
from threading import Thread

import pyarrow as pa
import pyarrow.parquet as pq
from psycopg.types.json import Jsonb

from . import config, db, feed_stream, history, qualification, strategy, watchlist
from .broker import BrokerError, gateway
from .qualification import baseline
from .storage import HistoryError, Store

__all__ = ["SCHEMA", "bars", "baseline", "qualify", "report", "run", "snapshot", "symbols"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS feed_plans(
  mapping text PRIMARY KEY, frozen timestamptz NOT NULL DEFAULT clock_timestamp(),
  definition jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS feed_state(
  singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), mapping text REFERENCES feed_plans,
  epoch bigint NOT NULL, updated timestamptz NOT NULL DEFAULT clock_timestamp(),
  status text NOT NULL, message text NOT NULL, quotes jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS feed_minutes(
  mapping text REFERENCES feed_plans, symbol text NOT NULL, at timestamptz NOT NULL,
  op numeric NOT NULL, hi numeric NOT NULL, lo numeric NOT NULL, cl numeric NOT NULL,
  volume numeric NOT NULL, vwap numeric NOT NULL, complete boolean NOT NULL,
  epoch bigint NOT NULL, archive text, PRIMARY KEY(mapping,symbol,at));
ALTER TABLE feed_minutes ADD COLUMN IF NOT EXISTS fault text;
ALTER TABLE feed_minutes ADD COLUMN IF NOT EXISTS observed numeric;
CREATE INDEX IF NOT EXISTS feed_by_time ON feed_minutes(mapping,at);
CREATE INDEX IF NOT EXISTS feed_by_symbol_time ON feed_minutes(symbol,at);
CREATE TABLE IF NOT EXISTS feed_subscriptions(
  sent timestamptz DEFAULT clock_timestamp(), conid text NOT NULL);
CREATE INDEX IF NOT EXISTS feed_pacing ON feed_subscriptions(sent);
CREATE TABLE IF NOT EXISTS feed_incidents(
  mapping text REFERENCES feed_plans, at timestamptz DEFAULT clock_timestamp(),
  detail text NOT NULL);
CREATE TABLE IF NOT EXISTS feed_reviews(
  mapping text REFERENCES feed_plans, at timestamptz DEFAULT clock_timestamp(),
  report jsonb NOT NULL, summary jsonb, PRIMARY KEY(mapping,at));
ALTER TABLE feed_reviews ADD COLUMN IF NOT EXISTS summary jsonb;
"""

BENCHMARKS = {"SPY", "QQQ", "DIA", "IWM"}
MAX_ARCHIVE = 32_000_000


def symbols() -> dict[str, str]:
    return _contracts(os.getenv("FEED_CONIDS", "").strip())


def _contracts(raw):
    result = {}
    if raw:
        for pair in raw.split(","):
            symbol, _, contract = pair.strip().partition(":")
            if (
                not re.fullmatch(watchlist.SYMBOL, symbol)
                or not re.fullmatch(r"[1-9][0-9]{0,11}", contract)
                or symbol in result
                or contract in result.values()
                or len(result) >= watchlist.LIMIT
            ):
                raise ValueError("Configure up to 85 unique SYMBOL:conid pairs.")
            result[symbol] = contract
    return result


def _plan(conn, state):
    start = os.getenv("FEED_START")
    multiplier = os.getenv("FEED_VOLUME_MULTIPLIER", "1")
    if multiplier not in ("1", "100"):
        raise ValueError("Set the verified IBKR volume multiplier to 1 or 100.")
    contracts = watchlist.active(conn)
    return {
        "account": state["account_digest"],
        **({"revision": state["watch_revision"]} if state["watch_revision"] else {}),
        "version": "ibkr-tws-receipt-volume-v1",
        "strategy": strategy.VERSION,
        "profile": config.PROFILE,
        "sectors": os.getenv("SECTORS", ""),
        "benchmark": os.getenv("BENCHMARK", "SPY"),
        "store": Store().identity,
        "thresholds": qualification.THRESHOLDS,
        "reference": qualification.REFERENCE,
        "contracts": contracts,
        "priority": list(contracts),
        "multiplier": int(multiplier),
        "units_confirmed": bool(os.getenv("FEED_VOLUME_MULTIPLIER")),
        "dates": qualification.cohort(date.fromisoformat(start)) if start else [],
    }


def _freeze(conn, plan):
    mapping = history._hash(history._json(plan))
    conn.execute(
        "INSERT INTO feed_plans(mapping,definition) VALUES(%s,%s) ON CONFLICT DO NOTHING",
        (mapping, Jsonb(plan)),
    )
    return mapping


def bars(conn, symbol: str, session: date, mapping: str):
    bounds = qualification.window(session)
    if not bounds:
        return []
    return conn.execute(
        """
        SELECT at,op AS open,hi AS high,lo AS low,cl AS close,volume,vwap,complete,archive,epoch,fault,observed
        FROM feed_minutes WHERE mapping=%s
        AND symbol=%s AND at >= %s AND at < %s ORDER BY at""",
        (mapping, symbol, *bounds),
    ).fetchall()


# Only the UI may span watchlist revisions. Evidence and signals stay on a frozen plan.
_CHART = """
    SELECT DISTINCT ON (m.symbol, m.at) m.*
    FROM feed_minutes m JOIN feed_plans p USING(mapping)
    JOIN watchlist w ON w.symbol=m.symbol
    CROSS JOIN (SELECT definition FROM feed_state JOIN feed_plans USING(mapping)) current_plan
    WHERE m.at >= %(start)s AND m.at < %(end)s
      AND p.definition->'contracts'->>m.symbol=w.conid
      AND p.definition->'account'=current_plan.definition->'account'
      AND p.definition->'profile'=current_plan.definition->'profile'
      AND p.definition->'store'=current_plan.definition->'store'
      AND p.definition->'version'=current_plan.definition->'version'
      AND p.definition->'multiplier'=current_plan.definition->'multiplier'
      AND p.definition->'units_confirmed'=current_plan.definition->'units_confirmed'
"""
_CHART_ORDER = " ORDER BY m.symbol, m.at, m.complete DESC, p.frozen DESC, m.mapping"


def chart_bars(conn, symbol, conid, session):
    bounds = qualification.window(session)
    if not bounds:
        return []
    return conn.execute(
        """SELECT at,op AS open,hi AS high,lo AS low,cl AS close,volume,vwap,complete FROM ("""
        + _CHART
        + " AND m.symbol=%(symbol)s AND w.conid=%(conid)s"
        + _CHART_ORDER
        + ") AS bars ORDER BY at",
        {"start": bounds[0], "end": bounds[1], "symbol": symbol, "conid": conid},
    ).fetchall()


def _display(conn, state, now):
    today = now.astimezone(history.NY).date()
    bounds = qualification.window(today)
    summary = {}
    count = 0
    if bounds and bounds[0] < now:
        count = int((min(bounds[1], now) - bounds[0]).total_seconds() // 60)
        summary = {
            r["symbol"]: r
            for r in conn.execute(
                """
            SELECT symbol, count(*) AS covered, sum(volume*vwap)/nullif(sum(volume),0) AS vwap
            FROM ("""
                + _CHART
                + " AND NOT w.archived AND m.complete"
                + _CHART_ORDER
                + ") AS bars GROUP BY symbol",
                {"start": bounds[0], "end": bounds[1]},
            )
        }
    rows = []
    for symbol, conid in state["definition"]["contracts"].items():
        quote = state["quotes"].get(symbol, {})
        at = quote.get("at")
        age = (now - datetime.fromisoformat(at)).total_seconds() if at else None
        day = summary.get(symbol)
        rows.append(
            {
                "symbol": symbol,
                "conid": conid,
                "bid": quote.get("bid"),
                "ask": quote.get("ask"),
                "last": quote.get("last"),
                "at": at,
                "realtime": bool(quote.get("realtime")),
                "fresh": bool(
                    state["status"] == "streaming"
                    and quote.get("realtime")
                    and age is not None
                    and 0 <= age <= feed_stream.MAX_AGE
                    and Decimal(quote["ask"]) >= Decimal(quote["bid"])
                ),
                "age_seconds": round(age, 3) if age is not None else None,
                "coverage": (day["covered"] if day else 0) / count if count else None,
                "vwap": str(day["vwap"]) if day and day["vwap"] else None,
            }
        )
    return rows


def report(conn) -> dict:
    """Full comparison for export. No disk reads or recomputation in web handlers."""
    return snapshot(conn, full_report=True)["qualification"]


def snapshot(conn, *, full_report=False) -> dict:
    state = conn.execute(
        """
        SELECT f.*, p.definition, c.epoch AS active_epoch, c.broker_status,c.store,c.watch_revision,
          c.heartbeat>clock_timestamp()-interval '45 seconds' AS healthy,
          CASE WHEN %s THEN r.report ELSE r.summary END AS report,r.at AS reviewed FROM feed_state f
        JOIN feed_plans p USING(mapping) CROSS JOIN control c
        LEFT JOIN LATERAL (SELECT report,summary,at FROM feed_reviews WHERE mapping=f.mapping
                          ORDER BY at DESC LIMIT 1) r ON true""",
        (full_report,),
    ).fetchone()
    if not state:
        return {
            "status": "disabled",
            "message": "Feed not configured.",
            "symbols": [],
            "mapping": "",
            "qualification": qualification.blank("No frozen feed mapping."),
        }
    now = datetime.now(UTC)
    if state["definition"].get("revision", 0) != state["watch_revision"]:
        state.update(status="waiting", message="Applying watchlist changes.", quotes={})
    elif state["status"] in ("streaming", "connecting") and (
        state["epoch"] != state["active_epoch"]
        or state["broker_status"] != "connected"
        or not state["healthy"]
        or now - state["updated"] > timedelta(seconds=10)
    ):
        state.update(status="waiting", message="Feed session stale or disconnected.", quotes={})
    report = state["report"] or qualification.blank("Waiting for compatibility review.")
    report["mapping"] = state["mapping"]
    report["dates"] = state["definition"].get("dates", [])
    report["reviewed_at"] = state["reviewed"].isoformat() if state["reviewed"] else None
    if full_report:
        report["definition"] = {
            k: v for k, v in state["definition"].items() if k not in ("account", "store")
        }
    if report["status"] == "Pass":
        if not (state["store"] or {}).get("ready"):
            report.update(status="Inconclusive", reason="Recording store unavailable.")
        elif now - state["reviewed"] > timedelta(minutes=30):
            report.update(status="Inconclusive", reason="Compatibility review has expired.")
        else:
            window = qualification.window(now.astimezone(history.NY).date())
            if (
                window
                and conn.execute(
                    """
                SELECT 1 FROM feed_incidents WHERE mapping=%s AND at BETWEEN %s AND %s
                UNION ALL SELECT 1 FROM feed_minutes WHERE mapping=%s AND at >=%s
                   AND ((archive IS NULL AND at < clock_timestamp()-interval '2 minutes')
                        OR NOT complete) LIMIT 1""",
                    (state["mapping"], *window, state["mapping"], window[0]),
                ).fetchone()
            ):
                report.update(
                    status="Inconclusive", reason="Gap in current-session recording or stream."
                )
    return {
        "status": state["status"],
        "message": state["message"],
        "mapping": state["mapping"],
        "symbols": _display(conn, state, now),
        "qualification": report,
    }


def _state(conn, mapping, epoch, status, message, quotes=None):
    conn.execute(
        """
        INSERT INTO feed_state(mapping,epoch,status,message,quotes) VALUES(%s,%s,%s,%s,%s)
        ON CONFLICT(singleton) DO UPDATE SET mapping=excluded.mapping, epoch=excluded.epoch,
        updated=clock_timestamp(), status=excluded.status,message=excluded.message,
        quotes=excluded.quotes""",
        (mapping, epoch, status, message, Jsonb(quotes or {})),
    )


def _incident(conn, mapping, reason):
    conn.execute("INSERT INTO feed_incidents(mapping,detail) VALUES(%s,%s)", (mapping, reason))
    db.audit(conn, "feed.interruption", reason)


def _archive(mapping, stamp, rows):
    """One immutable raw Parquet revision per closed minute batch."""
    destination = Store()
    output = io.BytesIO()
    packets = [event for _, minute in rows for event in minute.events]
    # Preserve sparse updates exactly as received within the field allowlist.
    table = pa.table({"event": [history._json(event) for event in packets]})
    pq.write_table(
        table.replace_schema_metadata({b"mapping": mapping.encode()}), output, compression="zstd"
    )
    data = output.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    if len(data) > MAX_ARCHIVE or not packets:
        raise HistoryError("Invalid recording size.")
    day = stamp.astimezone(history.NY).date().isoformat()
    key = f"market-data/ibkr/tws/date={day}/{digest}.parquet"
    manifest = history._json(
        {
            "sha256": digest,
            "key": key,
            "mapping": mapping,
            "minute": stamp.isoformat(),
            "rows": len(packets),
            "bytes": len(data),
        }
    )
    with destination.writer():
        destination.reserve(len(data) + len(manifest) + 200_000)
        destination.publish(key, data)
        destination.publish(f"manifests/ibkr/{digest}.json", manifest)
    return digest


def _recorder(queue):
    while True:
        mapping, stamp, rows = queue.get()
        try:
            digest = _archive(mapping, stamp, rows)
            with db.connect() as conn:
                conn.execute(
                    """UPDATE feed_minutes SET archive=%s
                    WHERE mapping=%s AND at=%s AND symbol=ANY(%s) AND archive IS NULL""",
                    (digest, mapping, stamp, [symbol for symbol, _ in rows]),
                )
        except Exception:  # noqa: BLE001 - archive errors must not stop the stream
            with db.connect() as conn:
                _incident(conn, mapping, "Missing IBKR recording. Verify shared storage.")


def _persist(conn, mapping, epoch, queue, closed):
    batches = {}
    for symbol, minute in closed:
        if minute.open is not None:
            conn.execute(
                """
                INSERT INTO feed_minutes(mapping,symbol,at,epoch,op,hi,lo,cl,volume,vwap,complete,fault,observed)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (
                    mapping,
                    symbol,
                    minute.at,
                    epoch,
                    *minute.values(),
                    ",".join(sorted(minute.faults)) or None,
                    minute.observed,
                ),
            )
        # Retain quote-only and same-minute reconnect fragments without inventing
        # an OHLC bar or overwriting an earlier incomplete one.
        if minute.events:
            batches.setdefault(minute.at, []).append((symbol, minute))
    # Archival must not race a rollback or hold a broker transaction during disk I/O.
    conn.commit()
    for stamp, rows in batches.items():
        try:
            queue.put_nowait((mapping, stamp, rows))
        except Full:
            _incident(conn, mapping, "Recording backlog. Observation evidence incomplete.")
            conn.commit()


def _ordered(contracts, broker):
    held = {row["symbol"] for key in ("positions", "orders") for row in broker.get(key, [])}
    benchmarks = BENCHMARKS | {os.getenv("BENCHMARK", "SPY")}
    return sorted(contracts, key=lambda s: (s not in held, s not in benchmarks))


def _paced(conn, conid):
    count = conn.execute("""SELECT count(*) AS n FROM feed_subscriptions
        WHERE sent > clock_timestamp() - interval '600 seconds'""").fetchone()["n"]
    if count >= 60:
        conn.commit()
        return False
    # The sole stream owner reserves the slot before sending a subscription.
    conn.execute("INSERT INTO feed_subscriptions(conid) VALUES(%s)", (conid,))
    conn.commit()
    return True


def _connected(state):
    if not state["worker_online"] or state["broker_status"] != "connected" or not state["broker"]:
        return False
    synced = datetime.fromisoformat(state["broker"]["synced_at"])
    return timedelta(0) <= datetime.now(UTC) - synced < timedelta(seconds=90)


def _update_books(books, contracts, multiplier, closed):
    """Preserve uninterrupted books and close removed symbols under their old plan."""
    for conid, book in list(books.items()):
        if contracts.get(book.symbol) == conid:
            continue
        if book.current:
            book.current.complete = False
            closed.append(book.close())
        del books[conid]
    for symbol, conid in contracts.items():
        if conid not in books:
            books[conid] = feed_stream.Book(symbol, conid, multiplier)


def _listen(conn, mapping, plan, state, queue):
    epoch = state["epoch"]
    books = {}
    _state(conn, mapping, epoch, "connecting", "Connecting to the authenticated IB Gateway stream.")
    conn.commit()
    next_check = next_subscribe = 0.0
    last_market_data = time.monotonic()
    closed = []
    day = None
    window = None
    session = gateway.session
    if not session or session.epoch != epoch:
        raise BrokerError("Waiting for IB Gateway.")
    revision = session.revision
    contracts = plan["contracts"]
    pending = []
    while session is gateway.session and session.ready and session.revision == revision:
        tick = time.monotonic()
        now = datetime.now(UTC)
        if tick >= next_check:
            state = db.control(conn)
            changed = state["watch_revision"] != plan.get("revision", 0)
            if changed:
                state = db.control(conn, lock=True)
            if state["epoch"] != epoch or not _connected(state):
                _state(conn, mapping, epoch, "waiting", "Waiting for a verified IBKR connection.")
                _incident(conn, mapping, "Broker session disconnected or superseded.")
                _update_books(books, {}, plan["multiplier"], closed)
                _persist(conn, mapping, epoch, queue, closed)
                return
            if changed or not books:
                if changed:
                    plan = _plan(conn, state)
                    contracts = plan["contracts"]
                _update_books(books, contracts, plan["multiplier"], closed)
                _persist(conn, mapping, epoch, queue, closed)
                closed.clear()
                active = gateway.call(session.retain(contracts))
                if not contracts:
                    return
                pending = _ordered(
                    [s for s, c in contracts.items() if c not in active], state["broker"]
                )
                if changed:
                    mapping = _freeze(conn, plan)
                last_market_data = tick
            if now.astimezone(history.NY).date() != day:
                day = now.astimezone(history.NY).date()
                window = qualification.window(day)
            for book in books.values():
                if book.current and now >= book.current.at + timedelta(seconds=63):
                    closed.append(book.close())
            quotes = {book.symbol: book.quote() for book in books.values()}
            ready = sum(row["realtime"] for row in quotes.values())
            if not window or not window[0] <= now < window[1]:
                last_market_data = tick
            elif tick - last_market_data > 90 and len(pending) < len(books):
                raise BrokerError("No current IBKR updates. Verify data entitlements.")
            message = f"{ready}/{len(books)} real-time contracts verified."
            if pending:
                message += f" {len(pending)} awaiting paced subscription."
            if not queue.empty():
                message += f" {queue.qsize()} recordings pending."
            _state(conn, mapping, epoch, "streaming", message, quotes)
            _persist(conn, mapping, epoch, queue, closed)
            closed.clear()
            next_check = tick + 0.5
        if pending and tick >= next_subscribe:
            conid = contracts[pending[0]]
            if _paced(conn, conid):
                profile = gateway.call(session.subscribe(pending[0], conid), timeout=5)
                if profile:
                    watchlist.save_profile(conn, pending[0], conid, profile)
                    conn.commit()
                pending.pop(0)
                next_subscribe = tick + 0.25
            else:
                next_subscribe = tick + 5
        try:
            packet = session.packets.get(timeout=0.25)
        except Empty:
            continue
        if session.revision != revision:
            break
        book = books.get(packet["conid"])
        if book is None or session.subscriptions.get(book.conid) is not packet["subscription"]:
            continue
        minute = book.update(packet, datetime.now(UTC), window)
        if book.at is not None:
            last_market_data = tick
        if minute:
            closed.append(minute)
    _update_books(books, {}, plan["multiplier"], closed)
    _persist(conn, mapping, epoch, queue, closed)
    raise BrokerError("IB Gateway interrupted. Waiting for fresh quotes.")


def _recorded(store, mapping, stamp, digest):
    if not digest or not history.DIGEST.fullmatch(digest):
        return False
    day = stamp.astimezone(history.NY).date()
    key = f"market-data/ibkr/tws/date={day}/{digest}.parquet"
    publication = json.loads(store.read(f"manifests/ibkr/{digest}.json", 65536))
    return (
        publication["mapping"] == mapping
        and publication["sha256"] == digest
        and publication["key"] == key
        and datetime.fromisoformat(publication["minute"]) == stamp
        and history._hash(store.read(key, MAX_ARCHIVE)) == digest
    )


def _day(conn, store, mapping, plan, session, issues, checked):
    day = session.isoformat()
    bounds = qualification.window(session)
    disruption = conn.execute(
        """SELECT count(*) AS n FROM feed_incidents
        WHERE mapping=%s AND at >=%s AND at <%s""",
        (mapping, *bounds),
    ).fetchone()["n"]
    conn.commit()
    if disruption:
        issues.add("Interrupted subscription or recording")
    for symbol in plan["contracts"]:
        live = bars(conn, symbol, session, mapping)
        conn.commit()
        try:
            revision, ref = qualification.reference(store, symbol, session)
        except FileNotFoundError:
            issues.add("Missing unadjusted Massive minute data")
            yield (
                {
                    "date": day,
                    "symbol": symbol,
                    "expected": 0,
                    "observed": 0,
                    "signals": 0,
                    "matched": 0,
                    "valid": False,
                    "close_bps": None,
                    "volume_pct": None,
                    "vwap_bps": None,
                    "missing_reference": True,
                },
                [],
                [],
            )
            continue
        if not live:
            issues.add("No IBKR recording for one or more sessions")
        for row in live:
            digest = row["archive"]
            key = (row["at"], digest)
            if key not in checked:
                try:
                    checked[key] = _recorded(store, mapping, row["at"], digest)
                except FileNotFoundError:
                    checked[key] = False
            if not checked[key]:
                issues.add("Missing or unverified raw recordings")
        result, close, vwap = qualification.compare(symbol, session, live, ref, revision)
        result["interruptions"] = disruption
        if not result["valid"]:
            issues.add("Incomplete reference, volume or VWAP evidence")
        yield result, close, vwap


def qualify(conn):
    """Run off the HTTP path. Caller owns a dedicated background connection."""
    frozen = conn.execute(
        """SELECT p.* FROM feed_plans p JOIN feed_state USING(mapping)"""
    ).fetchone()
    conn.commit()
    if not frozen or not frozen["definition"].get("dates"):
        return qualification.blank("Set FEED_START before the first observation session.")
    mapping = frozen["mapping"]
    plan = frozen["definition"]
    first = date.fromisoformat(plan["dates"][0])
    today = datetime.now(history.NY).date()
    sessions = [date.fromisoformat(day) for day in plan["dates"] if day < today.isoformat()]
    if not sessions:
        return qualification.blank("Waiting for the first frozen session to finish.")
    issues = set()
    if frozen["frozen"] >= qualification.window(first)[0]:
        issues.add("Plan frozen after observation began")
    if not plan["units_confirmed"]:
        issues.add("Confirm the TWS cumulative volume multiplier")
    symbols = set(plan["contracts"])
    if plan["benchmark"] not in symbols or len(symbols) < 3:
        issues.add("Include a benchmark and at least two other contracts")
    store = Store()
    days, closes, vwaps, checked = [], [], [], {}
    for session in sessions:
        for day, close, vwap in _day(conn, store, mapping, plan, session, issues, checked):
            days.append(day)
            closes.extend(close)
            vwaps.extend(vwap)
    report = qualification.summarize(days, closes, vwaps, len(sessions), len(symbols), issues)
    report["dates"] = plan["dates"]
    report["mapping"] = mapping
    report["strategy"] = plan["strategy"]
    report["weighting"] = (
        "IBKR sampled prices weighted by TWS cumulative deltas vs Massive minute VWAP"
    )
    if report["status"] == "Pass":
        # Do not erase a failed session simply because the next day looks better.
        last = sessions[-1]
        for day in history._sessions(last, today):
            session = date.fromisoformat(day)
            if session <= last or session >= today:
                continue
            start, end = qualification.window(session)
            if end - start != timedelta(minutes=390):
                continue
            drift = list(_day(conn, store, mapping, plan, session, issues, checked))
            report["monitor"] = [row for row, _, _ in drift]
            if issues or any(
                row["expected"] != row["observed"]
                or row["divergent"]
                or row["observed_fills"] is None
                or row["close_bps"] > plan["thresholds"]["close_bps"]
                or row["vwap_bps"] > plan["thresholds"]["vwap_bps"]
                or abs(row["volume_pct"]) > plan["thresholds"]["volume_pct"]
                for row, _, _ in drift
            ):
                report.update(
                    status="Inconclusive", reason=f"Review {day} for drift or missing data."
                )
                break
    return report


def _summary(report):
    # Full raw gap lists and paired observations are available from report().
    summary = {k: v for k, v in report.items() if k not in ("days", "monitor")}
    small = [
        {
            k: v
            for k, v in day.items()
            if k not in ("missing_minutes", "common_fills", "observed_fills")
        }
        for day in report["days"][-40:]
    ]
    return {**summary, "days": small, "total_symbol_days": len(report["days"])}


def _monitor():
    reviewed = None
    next_review = 0
    while True:
        time.sleep(5)
        mapping = None
        try:
            with db.connect() as conn:
                mapping = conn.execute("SELECT mapping FROM feed_state").fetchone()["mapping"]
                if mapping == reviewed and time.monotonic() < next_review:
                    continue
                report = qualify(conn)
        except Exception:  # noqa: BLE001 - do not leak object keys or raw provider data
            if not mapping:
                continue
            report = qualification.blank("Check recording store, reference coverage and checksums.")
        with db.connect() as conn:
            if conn.execute("SELECT mapping FROM feed_state").fetchone()["mapping"] != mapping:
                continue
            latest = conn.execute(
                "SELECT at,report FROM feed_reviews WHERE mapping=%s ORDER BY at DESC LIMIT 1",
                (mapping,),
            ).fetchone()
            if latest and report == latest["report"]:
                conn.execute(
                    "UPDATE feed_reviews SET at=clock_timestamp(), summary=%s WHERE mapping=%s AND at=%s",
                    (Jsonb(_summary(report)), mapping, latest["at"]),
                )
            else:
                conn.execute(
                    "INSERT INTO feed_reviews(mapping,report,summary) VALUES(%s,%s,%s)",
                    (mapping, Jsonb(report), Jsonb(_summary(report))),
                )
        reviewed = mapping
        next_review = time.monotonic() + 600


def run():
    """Run alongside the broker supervisor. Never authorise orders."""
    with db.connect() as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(8104) AS owned").fetchone()["owned"]:
            raise RuntimeError("Another market data worker is active")
        try:
            watchlist.seed(conn, symbols())
            plan = _plan(conn, db.control(conn))
        except (ValueError, HistoryError):
            mapping = _freeze(conn, {"contracts": {}, "error": True})
            _state(
                conn, mapping, 0, "error", "Check FEED_CONIDS, FEED_START and volume multiplier."
            )
            return
        mapping = _freeze(conn, plan)
        _state(conn, mapping, 0, "waiting", "Waiting for a verified IBKR connection.")
        conn.commit()
        queue = Queue(maxsize=8)
        Thread(target=_recorder, args=(queue,), daemon=True).start()
        Thread(target=_monitor, daemon=True).start()
        while True:
            state = db.control(conn)
            if state["watch_revision"] != plan.get("revision", 0):
                state = db.control(conn, lock=True)
                plan = _plan(conn, state)
                mapping = _freeze(conn, plan)
                _state(conn, mapping, 0, "waiting", "Waiting for a verified IBKR connection.")
            if not plan["contracts"]:
                _state(conn, mapping, 0, "disabled", "Add a symbol to start the watchlist.")
            conn.commit()
            session = gateway.session
            if not _connected(state) or (
                not plan["contracts"] and not (session and session.tickers)
            ):
                time.sleep(2)
                continue
            try:
                _listen(conn, mapping, plan, state, queue)
            except Exception as error:  # noqa: BLE001 - isolate the stream and redact provider errors
                conn.rollback()
                mapping = conn.execute("SELECT mapping FROM feed_state").fetchone()["mapping"]
                reason = (
                    str(error)
                    if isinstance(error, BrokerError)
                    else "IBKR stream unavailable. Verify login and data permissions."
                )
                _state(conn, mapping, state["epoch"], "error", reason)
                _incident(conn, mapping, reason)
                conn.commit()
                time.sleep(10)
