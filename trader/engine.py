"""Market observation, candidate evaluation and isolated paper dispatch."""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from functools import lru_cache
from statistics import mean
from uuid import uuid4

from opentelemetry import trace
from psycopg.types.json import Jsonb

from . import analyst, books, config, db, feed, paper, recovery, risk, strategy
from .telemetry import operation

SCHEMA = """
ALTER TABLE control ADD COLUMN IF NOT EXISTS account_digest text;
ALTER TABLE control ADD COLUMN IF NOT EXISTS fx text;
ALTER TABLE control ADD COLUMN IF NOT EXISTS refresh_requested boolean NOT NULL DEFAULT false;
ALTER TABLE control ADD COLUMN IF NOT EXISTS analyst_key boolean NOT NULL DEFAULT false;
ALTER TABLE control ADD COLUMN IF NOT EXISTS store_checked timestamptz;
ALTER TABLE control ADD COLUMN IF NOT EXISTS scan_at timestamptz;
ALTER TABLE control ADD COLUMN IF NOT EXISTS scanner jsonb NOT NULL DEFAULT '[]';
ALTER TABLE observations ADD COLUMN IF NOT EXISTS account_digest text;
CREATE TABLE IF NOT EXISTS opportunities(
    session date NOT NULL, symbol text NOT NULL, portfolio text NOT NULL, id uuid UNIQUE NOT NULL,
    signal jsonb NOT NULL, created timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(session,symbol,portfolio)
);
"""
BENCHMARK = os.getenv("BENCHMARK", "SPY")
REVIEWED = os.getenv("PAPER_REVIEWED_MAPPING", "")


def quote(conn, symbol):
    return next(
        (
            strategy.valid_quote(row)
            for row in feed.snapshot(conn)["symbols"]
            if row["symbol"] == symbol
        ),
        None,
    )


def ready(conn, mapping):
    current = db.control(conn)
    market = feed.snapshot(conn)
    now = datetime.now(UTC)
    reasons = []
    if config.LIVE or os.getenv("PAPER_EXECUTION") != "enabled":
        reasons.append("Paper execution disabled by deployment")
    if (
        not current["worker_online"]
        or not current["scan_at"]
        or (now - current["scan_at"]).total_seconds() > 30
    ):
        reasons.append("Waiting for the scanner")
    if (
        current["broker_status"] != "connected"
        or not current["broker"]
        or (now - datetime.fromisoformat(current["broker"]["synced_at"])).total_seconds() > 35
    ):
        reasons.append("Connect and reconcile IBKR")
    if not current["fx"]:
        reasons.append("USD/AUD broker FX unavailable")
    if not (
        (current["store"] or {}).get("ready")
        and current["store_checked"]
        and (now - current["store_checked"]).total_seconds() < 65
    ):
        reasons.append("Shared storage needs verification")
    if (
        market["status"] != "streaming"
        or not mapping
        or mapping != market.get("mapping")
        or market["qualification"]["status"] != "Pass"
    ):
        reasons.append("Feed qualification has not passed")
    if not REVIEWED or REVIEWED != mapping:
        reasons.append("Feed mapping awaits owner review")
    if not market["symbols"] or not any(
        q["symbol"] == BENCHMARK and strategy.valid_quote(q) for q in market["symbols"]
    ):
        reasons.append("Need a fresh real-time benchmark")
    if not analyst.available(analyst.usage(conn)):
        reasons.append("AI unavailable or budget exhausted")
    window = strategy.hours(strategy.session())
    if not window or not window[0] <= now < window[1] - timedelta(minutes=30):
        reasons.append("Outside the regular entry session")
    return reasons


def state(conn, current):
    market = feed.snapshot(conn)
    run = paper.snapshot(conn)
    run["forward"] = config.FORWARD
    run["blockers"] = ready(conn, market.get("mapping"))
    decisions = conn.execute("""SELECT id,at,symbol,portfolio,verdict,reason,latency_ms,
        cost_usd::text FROM decisions ORDER BY at DESC LIMIT 150""").fetchall()
    scanner = (
        current["scanner"]
        if current["broker_status"] == "connected"
        and current["scan_at"]
        and (datetime.now(UTC) - current["scan_at"]).total_seconds() < 30
        else []
    )
    eligibility = current.get("eligibility") if recovery.enabled() else None
    if eligibility and (
        not current["scan_at"] or (datetime.now(UTC) - current["scan_at"]).total_seconds() > 30
    ):
        eligibility = {"level": "unavailable", "message": "No scanner update for 30 seconds"}
    return {
        "run": run,
        "feed": market,
        "usage": analyst.usage(conn),
        "scanner": scanner,
        "eligibility": eligibility,
        "decisions": decisions,
    }


def post_decision_quote(candidate, after):
    # The analyst may have consumed most of the signal window. Wait without
    # holding a control lock and require an actual subsequent quote.
    until = min(after + timedelta(seconds=2), datetime.fromisoformat(candidate["expires_at"]))
    with db.connect() as conn:
        conn.autocommit = True
        while datetime.now(UTC) < until:
            latest = quote(conn, candidate["symbol"])
            if latest and datetime.fromisoformat(latest["quoted_at"]) > after:
                return latest
            time.sleep(0.1)
    return None


def evaluate(signal):
    with operation("candidate.evaluate"):
        decide(signal)


def decide(signal):
    candidate = signal["candidate"]
    portfolio = signal["portfolio"]
    evidence = signal["evidence"]
    reason = signal["blocked"]
    started = time.monotonic()
    nodes = []

    def node(label, status, message, values=None):
        nodes.append(
            {
                "id": str(len(nodes) + 1),
                "parent": nodes[-1]["id"] if nodes else None,
                "label": label,
                "status": status,
                "reason": message,
                "evidence": values or {},
            }
        )

    node(
        "Opening range",
        "passed",
        "First completed five-minute close above the opening high",
        {key: evidence[key] for key in ("high", "close", "bar_end")},
    )
    node(
        "Market inputs",
        "blocked" if reason else "passed",
        reason or "Current two-sided quote, fresh FX and session",
        {k: candidate.get(k) for k in ("ask", "bid", "quoted_at", "fx")},
    )
    failures = strategy.failed_filters(evidence) if portfolio != "A" else []
    filters = [item["reason"] for item in failures]
    if not reason and filters:
        reason = " · ".join(filters)
    node(
        "Context",
        "skipped" if portfolio == "A" else "blocked" if filters else "passed",
        "Mechanical control"
        if portfolio == "A"
        else " · ".join(filters) or "Context filters passed",
        {
            k: evidence[k]
            for k in (
                "relative_volume",
                "samples",
                "vwap_distance_bps",
                "market_bps",
                "sector_bps",
                "spread_bps",
            )
        },
    )
    cost, answer = None, None
    verdict = "blocked" if reason else "accepted"
    if not reason and portfolio in ("C", "D"):
        if datetime.fromisoformat(candidate["expires_at"]) <= datetime.now(UTC):
            verdict, reason = "expired", "Signal expired before inference"
        else:
            selected = {
                k: evidence[k]
                for k in (
                    "relative_volume",
                    "volatility_bps",
                    "spread_bps",
                    "market_bps",
                    "sector_bps",
                    "vwap_distance_bps",
                )
            }
            if portfolio == "D":
                selected.update(
                    rank=evidence["rank"],
                    positions=evidence["positions"],
                    open_risk_aud=evidence["open_risk_aud"],
                )
            answer, detail, cost = analyst.review(candidate, portfolio, selected)
            if not answer or answer["verdict"] != "ACCEPT":
                verdict = "skipped"
                reason = answer["rationale"] if answer else detail
        node(
            "Analyst",
            "passed" if answer and not reason else verdict,
            reason or answer["rationale"],
            answer,
        )
    else:
        node("Analyst", "skipped", "Mechanical book or earlier rejection", {"requested": False})
    next_quote = None
    if portfolio == "C" and not reason and candidate["run_id"]:
        next_quote = post_decision_quote(candidate, datetime.now(UTC))
    with db.connect() as conn:
        current = db.control(conn, lock=True)
        if conn.execute("SELECT 1 FROM decisions WHERE id=%s", (candidate["id"],)).fetchone():
            return
        shadow = books.shadow_plan(conn, signal, failures, datetime.now(UTC))
        if shadow:
            # Do not mutate the evidence shared with the C decision.
            evidence = {**evidence, "shadow": shadow}
            node(
                "Shadow portfolio",
                "blocked" if shadow["blocked"] else "passed",
                shadow["blocked"] or "Waiting for a new executable quote",
                shadow.get("plan"),
            )
        simulated = False
        if not reason:
            try:
                if not answer:
                    risk.check_quote(candidate, datetime.now(UTC))
                if datetime.now(UTC) >= datetime.fromisoformat(candidate["expires_at"]):
                    raise risk.PaperError("Expired after evaluation")
                cap = books.capacity(
                    conn, portfolio, candidate["sector"], strategy.session(), D(candidate["fx"])
                )
                plan = risk.size(
                    cap,
                    D(candidate["ask"]),
                    D(candidate["stop"]),
                    D(candidate["fx"]),
                    forward=config.FORWARD,
                )
                simulated = True
                node("Virtual risk", "passed", "Next eligible quote required", plan)
            except risk.PaperError as exc:
                verdict, reason = "blocked", str(exc)
                node("Virtual risk", "blocked", reason)
        if portfolio == "C" and simulated and candidate["run_id"]:
            try:
                latest = next_quote
                if not latest:
                    raise risk.PaperError("No executable quote after the analyst decision")
                if (
                    latest["conid"] != candidate["conid"]
                    or D(latest["ask"]) > D(candidate["ask"])
                    or D(latest["bid"]) <= D(candidate["stop"])
                ):
                    raise risk.PaperError("Quote moved outside approved price")
                plan = paper.reserve(conn, current, {**candidate, **latest})
                node("Paper reservation", "passed", "Reserved for final dispatch checks", plan)
            except risk.PaperError as exc:
                verdict, reason = "blocked", str(exc)
                node("Paper reservation", "blocked", reason)
        else:
            node("Paper reservation", "skipped", "No armed paper entry for this decision")
        trace_id = trace.get_current_span().get_span_context().trace_id
        conn.execute(
            """INSERT INTO decisions(id,session,symbol,portfolio,verdict,reason,latency_ms,cost_usd,
            strategy,model,trace_id,nodes,evidence,run_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                candidate["id"],
                candidate["session"],
                candidate["symbol"],
                portfolio,
                verdict,
                reason or "Accepted for next quote",
                int(1000 * (time.monotonic() - started)),
                cost,
                strategy.VERSION,
                analyst.MODEL if portfolio in ("C", "D") else None,
                f"{trace_id:032x}",
                Jsonb(nodes),
                Jsonb({**evidence, **candidate}),
                candidate["run_id"],
            ),
        )
        if shadow:
            # The B decision UUID is the unique key. Never duplicate a rejection for C.
            if not shadow["blocked"]:
                books.enqueue(conn, candidate, books.SHADOW, False)
        elif not signal["blocked"] and not (config.FORWARD and portfolio == "C" and failures):
            books.enqueue(
                conn, candidate, portfolio, simulated, answer and answer["target"] == "tight"
            )


@lru_cache(maxsize=500)
def _prior(symbol, day, minutes, bucket):
    return feed.baseline(symbol, day, minutes)


def scan(conn, market, current, day, window):
    opening, closing = window
    rows = {
        item["symbol"]: feed.bars(conn, item["symbol"], day, market["mapping"])
        for item in market["symbols"]
    }
    candidates = []
    now = datetime.now(UTC)
    recovering = recovery.enabled()
    if recovering:
        # Only a closed five-minute boundary can trigger. Ignore a newer partial bucket.
        expected = max(0, int((now - opening).total_seconds() // 300) * 5)
        boundary = opening + timedelta(minutes=expected)
        observed = max(0, int(((now - opening).total_seconds() - 4) // 60))
        rows = recovery.overlay(conn, market["mapping"], rows, opening, now)
        health_rows = rows
        rows = {s: [r for r in data if r["at"] < boundary] for s, data in rows.items()}
        fx_ok = bool(
            current["fx"]
            and current["broker"]
            and 0
            <= (now - datetime.fromisoformat(current["broker"]["synced_at"])).total_seconds()
            <= 35
        )
        missing_history = set()
        repaired = {
            s: [r["digest"] for r in data if r.get("source")]
            for s, data in rows.items()
            if any(r.get("source") for r in data)
        }
    synchronized = {}
    run = paper.snapshot(conn)
    discretion = conn.execute("""SELECT count(*) AS positions, coalesce(sum(risk_aud),0) AS risk
        FROM virtual_trades WHERE portfolio='D' AND status='open' AND NOT hypothetical""").fetchone()
    for ticker in market["symbols"]:
        symbol = ticker["symbol"]
        data = rows[symbol]
        q = strategy.valid_quote(ticker)
        if (
            (recovering and len(data) != expected)
            or not data
            or not strategy.continuous(data, opening)
        ):
            candidates.append(
                (
                    {
                        "symbol": symbol,
                        "status": "waiting",
                        "reason": (recovering and recovery.gap_reason(data, opening, expected))
                        or "Waiting for contiguous session bars",
                        "at": now.isoformat(),
                        "score": None,
                    },
                    None,
                )
            )
            continue
        # A delayed scan must not treat a later, incomplete five-minute candle as confirmation.
        count = len(data) // 5 * 5
        sample = data[:count] or data
        end = sample[-1]["at"] + timedelta(minutes=1)
        sector = strategy.classify(symbol)
        if len(sample) not in synchronized:
            synchronized[len(sample)] = {
                name: strategy.change(series[: len(sample)])
                for name, series in rows.items()
                if len(series) >= len(sample)
                and strategy.continuous(series[: len(sample)], opening)
            }
        moves = synchronized[len(sample)]
        peers = [
            m
            for s, m in moves.items()
            if s != symbol and strategy.classify(s) == sector and m is not None
        ]
        prior = (
            _prior(symbol, day, len(sample), int(now.timestamp() // 300))
            if not recovering or sector not in (None, "Benchmark")
            else {}
        )
        if recovering and (prior.get("samples", 0) < 5 or not prior.get("volume")):
            missing_history.add(symbol)
        evidence = strategy.features(
            symbol, sample, q, prior, moves.get(BENCHMARK), mean(peers) if peers else None
        )
        evidence.update(
            bar_end=end.isoformat(),
            positions=discretion["positions"],
            open_risk_aud=str(discretion["risk"]),
            revisions=prior.get("revisions", []),
        )
        if recovering:
            evidence["bar_source"] = recovery.VERSION
            evidence["repairs"] = {
                s: hashes
                for s, hashes in repaired.items()
                if s == BENCHMARK or strategy.classify(s) == sector
            }
        reason = None
        if not q or datetime.fromisoformat(q["quoted_at"]) < end:
            reason = "Need an entitled quote under two seconds old"
        elif (
            (recovering and not fx_ok)
            or not current["fx"]
            or not current["broker"]
            or (now - datetime.fromisoformat(current["broker"]["synced_at"])).total_seconds() > 35
        ):
            reason = "Missing current account FX"
        elif not sector or sector == "Benchmark" or symbol == BENCHMARK:
            reason = "Benchmark or missing sector classification"
        elif not evidence["target"] or D(q["bid"]) <= D(evidence["stop"]):
            reason = "Invalid stop distance"
        elif now >= closing - timedelta(minutes=30):
            reason = "Entry window closed"
        event = strategy.breakout(sample) and (
            not recovering or (sector not in (None, "Benchmark") and symbol != BENCHMARK)
        )
        # Wait for a usable quote on the new bar before consuming the one
        # opportunity per book. Still journal an expiry if none arrives.
        if (
            event
            and (
                not q
                or datetime.fromisoformat(q["quoted_at"]) < end
                or (
                    recovering
                    and (
                        not fx_ok
                        or moves.get(BENCHMARK) is None
                        or not peers
                        or not prior.get("volume")
                    )
                )
            )
            and now < end + timedelta(seconds=45)
        ):
            event = False
        if event and not (end <= now < end + timedelta(seconds=45)):
            reason = "Signal expired"
        if recovering and not peers and sector not in (None, "Benchmark") and symbol != BENCHMARK:
            detail = recovery.peer_gap_reason(rows, symbol, opening, expected)
            reason = f"{reason} · {detail}" if reason else detail
        proposal = {
            "symbol": symbol,
            "sector": sector,
            "stop": evidence["stop"],
            "target": evidence["target"],
            "session": day.isoformat(),
            "fx": current["fx"],
            "mapping": market["mapping"],
            "run_id": run["run_id"] if run["running"] else None,
            "expires_at": (end + timedelta(seconds=45)).isoformat(),
            **(q or {}),
        }
        size = None
        if not reason and count >= 15:
            try:
                size = paper.preview(
                    conn,
                    current,
                    {**proposal, "expires_at": (now + timedelta(seconds=30)).isoformat()},
                )["quantity"]
            except risk.PaperError as exc:
                evidence["paper_risk"] = str(exc)
        board = {k: v for k, v in evidence.items() if k not in ("dates", "revisions")}
        board.update(
            at=now.isoformat(),
            quantity=size,
            status="blocked" if reason else "breakout" if event else "watching",
            reason=reason or ("Confirmed breakout" if event else "Waiting for breakout"),
        )
        candidates.append(
            (
                board,
                {"candidate": proposal, "evidence": evidence, "blocked": reason} if event else None,
            )
        )
    if recovering:
        health = recovery.coverage(
            health_rows,
            opening,
            observed,
            BENCHMARK,
            fx_ok,
            now,
            closing,
            {q["symbol"]: q for q in market["symbols"]},
            missing_history,
        )
        recovery.status(conn, current, health)
    candidates.sort(key=lambda pair: D(pair[0].get("score") or "-Infinity"), reverse=True)
    queued = []
    for rank, (_, signal) in enumerate(candidates, 1):
        if not signal:
            continue
        signal["evidence"]["rank"] = rank
        portfolios = "BC" if config.FORWARD else "ABCD"
        for portfolio in portfolios:
            item = {
                **signal,
                "portfolio": portfolio,
                "candidate": {**signal["candidate"], "id": str(uuid4())},
            }
            if conn.execute(
                """INSERT INTO opportunities(session,symbol,portfolio,id,signal)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (day, item["candidate"]["symbol"], portfolio, item["candidate"]["id"], Jsonb(item)),
            ).rowcount:
                queued.append(item)
    conn.execute(
        "UPDATE control SET scanner=%s,scan_at=now()", (Jsonb([row for row, _ in candidates[:50]]),)
    )
    return queued


def run():
    with ThreadPoolExecutor(4, thread_name_prefix="analyst") as pool:
        pending = []
        with db.connect() as conn:
            # Never retry an interrupted model call or resurrect its paper approval.
            unfinished = conn.execute("""SELECT signal FROM opportunities o LEFT JOIN decisions d USING(id)
                WHERE d.id IS NULL""").fetchall()
            for r in unfinished:
                pending.append(
                    pool.submit(
                        evaluate, {**r["signal"], "blocked": "Worker restarted before decision"}
                    )
                )
        while True:
            time.sleep(4)
            for task in pending:
                if task.done():
                    task.result()
            pending = [task for task in pending if not task.done()]
            day = strategy.session()
            window = strategy.hours(day)
            with db.connect() as conn:
                current = db.control(conn)
                market = feed.snapshot(conn)
                if (
                    current["broker_status"] != "connected"
                    or not window
                    or not market["symbols"]
                    or (recovery.enabled() and market["status"] != "streaming")
                    or not window[0] <= datetime.now(UTC) < window[1]
                ):
                    unavailable = bool(
                        window
                        and window[0] <= datetime.now(UTC) < window[1] - timedelta(minutes=30)
                    )
                    recovery.status(
                        conn,
                        current,
                        {
                            "level": "unavailable",
                            "message": "Scanner unavailable · no broker or contracts",
                        }
                        if unavailable
                        else None,
                    )
                    conn.execute("UPDATE control SET scanner='[]',scan_at=now()")
                    continue
                settings = Jsonb(
                    {
                        **(
                            {
                                "forward": "BC-v1",
                                **({"recovery": recovery.VERSION} if recovery.enabled() else {}),
                            }
                            if config.FORWARD
                            else {}
                        ),
                        "sectors": os.getenv("SECTORS", ""),
                        "benchmark": BENCHMARK,
                        "rates": analyst.RATES,
                        "prompt": analyst.PROMPT,
                        "ai": analyst.usage(conn)["configured"],
                        "caps": [str(analyst.DAILY), str(analyst.MONTHLY)],
                    }
                )
                cohort = (market["mapping"], strategy.VERSION, analyst.MODEL, settings)
                conn.execute(
                    """INSERT INTO experiment_days(session,mapping,strategy,model,settings)
                    VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (day, *cohort),
                )
                frozen = conn.execute(
                    """SELECT (mapping,strategy,model,settings) IS NOT DISTINCT FROM
                    (%s,%s,%s,%s) AS matches FROM experiment_days WHERE session=%s""",
                    (*cohort, day),
                ).fetchone()["matches"]
                conn.execute(
                    """UPDATE experiment_days SET last_seen=now(),
                    interrupted=interrupted OR %s OR
                      coalesce(now()-last_seen>interval '60 seconds',false)
                    WHERE session=%s""",
                    (not frozen or market["status"] != "streaming", day),
                )
                if not frozen:
                    recovery.status(
                        conn,
                        current,
                        {
                            "level": "unavailable",
                            "message": "Scanner unavailable · session settings changed",
                        },
                    )
                    conn.execute("UPDATE control SET scanner='[]',scan_at=NULL")
                    paper.stop(conn, "Experiment settings changed during the session.")
                    continue
                batch = scan(conn, market, current, day, window)
            for item in batch:
                if item["portfolio"] in ("A", "B"):
                    evaluate(item)
                else:
                    pending.append(pool.submit(evaluate, item))


def simulate():
    while True:
        time.sleep(0.5)
        day = strategy.session()
        window = strategy.hours(day)
        if not window:
            continue
        with db.connect() as conn:
            current = db.control(conn)
            if current["broker_status"] != "connected":
                continue
            quotes = {r["symbol"]: strategy.valid_quote(r) for r in feed.snapshot(conn)["symbols"]}
            synced = datetime.fromisoformat(current["broker"]["synced_at"])
            fx = current["fx"] if 0 <= (datetime.now(UTC) - synced).total_seconds() <= 35 else None
            books.step(conn, quotes, D(fx) if fx else None, day, window[1])
