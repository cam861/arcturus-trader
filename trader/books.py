"""Isolated quote-based research books. No access to a broker transport."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

from . import config, risk

SHADOW = "S"

SCHEMA = """
CREATE TABLE IF NOT EXISTS experiment_days(
    session date PRIMARY KEY, mapping text NOT NULL, strategy text NOT NULL,
    model text, settings jsonb NOT NULL, opened timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE experiment_days ADD COLUMN IF NOT EXISTS last_seen timestamptz;
ALTER TABLE experiment_days ADD COLUMN IF NOT EXISTS interrupted boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS decisions(
    id uuid PRIMARY KEY, at timestamptz NOT NULL DEFAULT clock_timestamp(),
    session date NOT NULL REFERENCES experiment_days(session), symbol text NOT NULL,
    portfolio text NOT NULL, verdict text NOT NULL, reason text NOT NULL,
    latency_ms int NOT NULL, cost_usd numeric, strategy text NOT NULL, model text,
    trace_id text NOT NULL, nodes jsonb NOT NULL, evidence jsonb NOT NULL, run_id uuid,
    UNIQUE(session,symbol,portfolio)
);
CREATE INDEX IF NOT EXISTS recent_decisions ON decisions(at DESC);
CREATE TABLE IF NOT EXISTS virtual_trades(
    decision uuid PRIMARY KEY REFERENCES decisions, portfolio text NOT NULL, session date NOT NULL,
    hypothetical boolean NOT NULL, symbol text NOT NULL, sector text NOT NULL,
    status text NOT NULL DEFAULT 'waiting', after_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expiry timestamptz NOT NULL, quantity int, entry numeric, stop numeric NOT NULL, target numeric NOT NULL,
    entry_at timestamptz, entry_fx numeric, risk_aud numeric, mark numeric, marked_at timestamptz,
    exit_at timestamptz, exit numeric, exit_fx numeric, reason text, net_aud numeric, turnover_aud numeric
);
ALTER TABLE virtual_trades ADD COLUMN IF NOT EXISTS mark_fx numeric;
ALTER TABLE virtual_trades ADD COLUMN IF NOT EXISTS floor_override boolean NOT NULL DEFAULT false;
CREATE INDEX IF NOT EXISTS virtual_active ON virtual_trades(status) WHERE status IN ('open','waiting');
"""


def enqueue(conn, candidate, portfolio, accepted, tight=False):
    if portfolio == SHADOW and (not config.FORWARD or accepted or tight):
        raise ValueError("The shadow portfolio only accepts hypothetical forward signals.")
    if not candidate.get("target") or not candidate.get("sector") or not candidate.get("fx"):
        return
    target = D(candidate["target"])
    if tight:
        target = (D(candidate["ask"]) + target) / 2
    conn.execute(
        """INSERT INTO virtual_trades(decision,portfolio,session,hypothetical,symbol,sector,
        expiry,stop,target) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            candidate["id"],
            portfolio,
            candidate["session"],
            not accepted,
            candidate["symbol"],
            candidate["sector"],
            candidate["expires_at"],
            candidate["stop"],
            target,
        ),
    )


def capacity(conn, book, sector, day, fx):
    # S compounds its own rejections. Legacy what-ifs never consume B/C capital.
    hypothetical = book == SHADOW
    week = day - timedelta(days=day.weekday())
    totals = conn.execute(
        """SELECT
        coalesce(sum(net_aud),0) AS pnl,
        coalesce(sum(net_aud) FILTER (WHERE session<%s),0) AS day_pnl,
        coalesce(sum(net_aud) FILTER (WHERE session<%s),0) AS week_pnl,
        coalesce(-sum(least(net_aud,0)) FILTER (WHERE session=%s),0) AS day_loss,
        coalesce(-sum(least(net_aud,0)) FILTER (WHERE session>=%s),0) AS week_loss
        FROM virtual_trades WHERE portfolio=%s AND hypothetical=%s AND status='closed'
        AND session IN (
            SELECT prior.session FROM experiment_days prior JOIN experiment_days current_day
              ON current_day.session=%s AND prior.session<=current_day.session
              AND (prior.mapping,prior.strategy,prior.model,prior.settings) IS NOT DISTINCT FROM
                  (current_day.mapping,current_day.strategy,current_day.model,current_day.settings)
        )""",
        (day, week, day, week, book, hypothetical, day),
    ).fetchone()
    active = conn.execute(
        """SELECT * FROM virtual_trades WHERE portfolio=%s AND hypothetical=%s
            AND status='open'""",
        (book, hypothetical),
    ).fetchall()
    if any(r["session"] != day for r in active):
        raise risk.PaperError("Earlier session has unresolved simulated exposure.")
    allocation = risk.ALLOCATION
    equity = (
        allocation
        + totals["pnl"]
        + sum((r["mark"] * fx - r["entry"] * r["entry_fx"]) * r["quantity"] for r in active)
    )
    gross = sum(r["mark"] * r["quantity"] * fx for r in active)
    return risk.Capacity(
        equity,
        equity - gross,
        allocation + (totals["day_pnl"] if config.FORWARD else min(0, totals["day_pnl"])),
        allocation + (totals["week_pnl"] if config.FORWARD else min(0, totals["week_pnl"])),
        totals["day_loss"],
        totals["week_loss"],
        sum(r["risk_aud"] for r in active),
        gross,
        sum(r["mark"] * r["quantity"] * fx for r in active if r["sector"] == sector),
        len(active),
    )


def shadow_plan(conn, signal, failures, now):
    """Audit a rejected B decision once. Only the strategy filters may be waived."""
    if not config.FORWARD or signal["portfolio"] != "B" or not failures:
        return None
    candidate = signal["candidate"]
    item = {"version": 1, "filters": failures, "blocked": signal["blocked"]}
    if item["blocked"]:
        return item
    if any(f["value"] is None for f in failures):
        item["blocked"] = "Incomplete filter inputs"
        return item
    try:
        risk.check_quote(candidate, now)
        if not candidate.get("target") or not candidate.get("fx"):
            raise risk.PaperError("Missing target or FX")
        day = date.fromisoformat(candidate["session"])
        fx = D(candidate["fx"])
        cap = capacity(conn, SHADOW, candidate["sector"], day, fx)
        item["equity_aud"] = str(cap.equity)
        item["plan"] = risk.size(cap, D(candidate["ask"]), D(candidate["stop"]), fx, forward=True)
    except risk.PaperError as exc:
        item["blocked"] = str(exc)
    return item


def step(conn, quotes, fx, day, close):
    now = datetime.now(UTC)
    for row in conn.execute("""SELECT * FROM virtual_trades WHERE status IN ('waiting','open')
            ORDER BY after_at FOR UPDATE""").fetchall():
        if row["portfolio"] == SHADOW and not config.FORWARD:
            continue
        key = row["decision"]
        waiting = row["status"] == "waiting"
        if waiting and (now >= row["expiry"] or row["session"] != day):
            conn.execute(
                "UPDATE virtual_trades SET status='expired',reason='No timely executable quote' WHERE decision=%s",
                (key,),
            )
            continue
        q = quotes.get(row["symbol"])
        if not q or not fx or row["session"] != day or now >= close:
            continue
        stamp = datetime.fromisoformat(q["quoted_at"])
        if stamp <= max(row["after_at"], row["marked_at"] or row["after_at"]):
            continue
        bid, ask = D(q["bid"]), D(q["ask"])
        if waiting:
            try:
                if (
                    now >= close - timedelta(minutes=30)
                    or not row["stop"] < bid <= ask < row["target"]
                ):
                    raise risk.PaperError("Outside executable entry window.")
                cap = capacity(conn, row["portfolio"], row["sector"], day, fx)
                size = risk.size(cap, ask, row["stop"], fx, forward=config.FORWARD)
            except risk.PaperError as exc:
                conn.execute(
                    "UPDATE virtual_trades SET status='blocked',reason=%s WHERE decision=%s",
                    (str(exc), key),
                )
                continue
            conn.execute(
                """UPDATE virtual_trades SET status='open',entry_at=%s,entry=%s,entry_fx=%s,
                quantity=%s,risk_aud=%s,mark=%s,marked_at=%s,mark_fx=%s,floor_override=%s WHERE decision=%s""",
                (
                    stamp,
                    ask,
                    fx,
                    size["quantity"],
                    size["risk_aud"],
                    bid,
                    stamp,
                    fx,
                    size.get("floor_override", False),
                    key,
                ),
            )
            continue
        reason = (
            "stop"
            if bid <= row["stop"]
            else "target"
            if bid >= row["target"]
            else "session close"
            if now >= close - timedelta(minutes=10)
            else None
        )
        if reason:
            proceeds = bid * row["quantity"] * fx
            cost = row["entry"] * row["quantity"] * row["entry_fx"]
            fees = risk.ROUND_TRIP_USD * (fx + row["entry_fx"]) / 2
            conn.execute(
                """UPDATE virtual_trades SET status='closed',exit_at=%s,exit=%s,exit_fx=%s,
                reason=%s,net_aud=%s,turnover_aud=%s,mark=%s,marked_at=%s,mark_fx=%s WHERE decision=%s""",
                (
                    stamp,
                    bid,
                    fx,
                    reason,
                    proceeds - cost - fees,
                    proceeds + cost,
                    bid,
                    stamp,
                    fx,
                    key,
                ),
            )
        else:
            conn.execute(
                "UPDATE virtual_trades SET mark=%s,marked_at=%s,mark_fx=%s WHERE decision=%s",
                (bid, stamp, fx, key),
            )
