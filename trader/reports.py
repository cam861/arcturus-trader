"""Daily session blocks, paper observations and exports over a single database snapshot."""

import csv
import io
import json
import random
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal as D
from hashlib import sha256
from statistics import mean

from . import books, config, db, strategy
from .risk import ALLOCATION, ROUND_TRIP_USD

VERSION = "evaluation-1"
KINDS = {
    "books",
    "daily",
    "decisions",
    "reviews",
    "trades",
    "usage",
    "reconciliation",
    "outcomes",
    "shadow",
    "comparison",
    "executions",
}


def text(x):
    return str(x) if x is not None else None


def interval(paired):
    # Fixed random seed makes the paired session bootstrap reproducible.
    if len(paired) < 2:
        return None, None
    rng = random.Random(289)
    samples = sorted(sum(rng.choices(paired, k=len(paired))) for _ in range(1000))
    return samples[24], samples[974]


def cohort(day):
    settings = [day[k] for k in ("mapping", "strategy", "model", "settings")]
    return sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()


def compare(daily, high, low):
    if len({row.get("cohort") for row in daily}) > 1:
        daily = []
    values = {(row["session"], row["portfolio"]): row["net_aud"] for row in daily}
    paired = []
    for day in sorted({d for d, _ in values}):
        hi, lo = values.get((day, high)), values.get((day, low))
        if hi is not None and lo is not None:
            paired.append(D(hi) - D(lo))
    lower, upper = interval(paired)
    return {
        "pair": high + "-" + low,
        "sessions": len(paired),
        "net_aud": text(sum(paired) if paired else None),
        "low_aud": text(lower),
        "high_aud": text(upper),
    }


def summary(days, trades, charges, book):
    daily = []
    equity = peak = ALLOCATION
    drawdown = D(0)
    net = []
    usd = aud = turnover = D(0)
    homogeneous = len({cohort(d) for d in days}) == 1
    known = bool(days) and homogeneous
    for d in days:
        day = d["session"]
        positions = trades[(day, book)]
        fees = charges[(day, book)]
        unresolved = any(t["status"] in ("open", "waiting") for t in positions)
        pending = any(f["cost_usd"] is None for f in fees)
        if d["settings"].get("forward") == "BC-v1" and book not in ("B", "C"):
            known = False
            continue
        if book in ("C", "D") and not d["settings"].get("ai"):
            pending = True
        if pending or unresolved or not d["complete"]:
            known = False
        cost = sum(f["cost_usd"] * f["fx"] for f in fees if f["cost_usd"] is not None)
        usd += sum(f["cost_usd"] for f in fees if f["cost_usd"] is not None)
        aud += cost
        closed = [t for t in positions if t["status"] == "closed"]
        turnover += sum(t["turnover_aud"] for t in closed)
        results = [t["net_aud"] for t in closed]
        net.extend(results)
        pnl = sum(results) - cost
        equity += pnl
        peak = max(peak, equity)
        drawdown = max(drawdown, (peak - equity) * 100 / peak)
        daily.append(
            {
                "session": day,
                "portfolio": book,
                "net_aud": text(pnl) if not (unresolved or pending or not d["complete"]) else None,
                "equity_aud": text(equity) if known else None,
                "trades": len(results),
                "cost_aud": text(cost) if not pending else None,
                "mapping": d["mapping"],
                "strategy": d["strategy"],
                "cohort": cohort(d),
                "complete_feed": d["complete"],
                "gross_aud": text(sum(results) + sum(t["fees_aud"] for t in closed))
                if not unresolved and d["complete"]
                else None,
                "trading_net_aud": text(sum(results)) if not unresolved and d["complete"] else None,
            }
        )
    gains = sum(v for v in net if v > 0)
    losses = -sum(v for v in net if v < 0)
    return daily, {
        "portfolio": book,
        "sessions": len(daily),
        "trades": len(net),
        "net_aud": text(equity - ALLOCATION) if known else None,
        "return_pct": text((equity / ALLOCATION - 1) * 100) if known else None,
        "hit_pct": text(D(sum(v > 0 for v in net)) * 100 / len(net)) if net else None,
        "profit_factor": text(gains / losses) if losses else None,
        "mean_aud": text(mean(net)) if net else None,
        "turnover_aud": text(turnover) if days else None,
        "max_drawdown_pct": text(drawdown) if known else None,
        "cost_usd": text(usd) if known else None,
        "cost_aud": text(aud) if known else None,
        "eligible": known and homogeneous and len(days) >= 60 and len(net) >= 200,
    }


def reconcile(conn, start, end, digest):
    # Daily boundary values stay separate from virtual marks. Missing external cash flows
    # and FX attribution cannot be inferred from the portfolio endpoint.
    rows = conn.execute(
        """WITH snapshots AS (
        SELECT (at AT TIME ZONE 'America/New_York')::date AS session, at, snapshot
        FROM observations WHERE account_digest=%s
    ), first AS (SELECT DISTINCT ON (session) * FROM snapshots WHERE session BETWEEN %s AND %s
                 ORDER BY session,at), last AS (
        SELECT DISTINCT ON (session) * FROM snapshots WHERE session BETWEEN %s AND %s ORDER BY session,at DESC)
        SELECT first.session,first.at AS initial,last.at AS final,first.snapshot AS a,last.snapshot AS b
        FROM first JOIN last USING(session) ORDER BY session DESC""",
        (digest, start, end, start, end),
    )
    result = []
    for r in rows:
        a, b = r["a"], r["b"]

        def delta(key, a=a, b=b):
            if a.get(key) is None or b.get(key) is None or a.get("currency") != b.get("currency"):
                return None
            return D(b[key]) - D(a[key])

        equity = delta("net_liquidation")
        realized = delta("realized_pnl")
        marks = delta("unrealized_pnl")
        difference = None
        status = "Incomplete observations"
        if None not in (equity, realized, marks) and r["initial"] != r["final"]:
            difference = equity - realized - marks
            status = "Unexplained difference" if difference else "Cash flows and FX unverified"
        result.append(
            {
                "session": r["session"],
                "currency": b["currency"],
                "opening": a["net_liquidation"],
                "closing": b["net_liquidation"],
                "realized": text(realized),
                "unrealized_change": text(marks),
                "difference": text(difference),
                "status": status,
                "from": r["initial"],
                "to": r["final"],
            }
        )
    return result


def coverage(conn, mapping, window):
    # A connected but unentitled feed must never count as a no-trade day.
    expected = int((window[1] - window[0]).total_seconds() // 60)
    observed = conn.execute(
        """SELECT count(*) AS symbols, min(minutes) AS minimum FROM (
            SELECT c.symbol,count(m.at) AS minutes
            FROM feed_plans p CROSS JOIN LATERAL jsonb_object_keys(p.definition->'contracts') AS c(symbol)
            LEFT JOIN feed_minutes m ON m.mapping=p.mapping AND m.symbol=c.symbol
                AND m.at >=%s AND m.at <%s AND m.complete AND m.archive IS NOT NULL
            WHERE p.mapping=%s
            GROUP BY c.symbol
        ) AS counts""",
        (*window, mapping),
    ).fetchone()
    return observed["symbols"] > 0 and observed["minimum"] == expected


def forward_reviews(decisions, entries):
    """One C decision per symbol/session. Keep independent fills and what-ifs distinct."""
    by_id = {t["decision"]: t for t in entries}
    controls = {(d["session"], d["symbol"]): d for d in decisions if d["portfolio"] == "B"}
    rows = []
    for item in decisions:
        if item["portfolio"] != "C":
            continue
        node = item.get("analyst") or {}
        evidence = node.get("evidence") or {}
        opinion = evidence.get("verdict")
        if opinion not in ("ACCEPT", "PASS"):
            opinion = (
                "Not asked"
                if not node
                or evidence.get("requested") is False
                or node.get("reason") == "Mechanical book or earlier rejection"
                else "No decision"
            )
        peer = controls.get((item["session"], item["symbol"]))
        control = by_id.get(peer["id"]) if peer else None
        trial = by_id.get(item["id"])

        def outcome(trade, hypothetical=False):
            if not trade or bool(trade["hypothetical"]) != hypothetical:
                return None
            return text(trade["net_aud"]) if trade["status"] == "closed" else None

        def status(trade, decision):
            if trade and not trade["hypothetical"]:
                return trade["status"]
            return decision["verdict"] if decision else "Missing"

        rows.append(
            {
                "id": item["id"],
                "session": item["session"],
                "at": item["at"],
                "symbol": item["symbol"],
                "opinion": opinion,
                "reason": evidence.get("rationale") or item["reason"],
                "invalidation": evidence.get("invalidation"),
                "model": item["model"],
                "latency_ms": item["latency_ms"],
                "cost_usd": item["cost_usd"],
                "b_status": status(control, peer),
                "b_net_aud": outcome(control),
                "c_status": status(trial, item),
                "c_net_aud": outcome(trial),
                "c_what_if_aud": outcome(trial, True) if opinion == "PASS" else None,
                "c_quantity": trial["quantity"] if trial and not trial["hypothetical"] else None,
                "c_risk_aud": text(trial["risk_aud"])
                if trial and not trial["hypothetical"]
                else None,
                "c_floor_override": trial.get("floor_override", False)
                if trial and not trial["hypothetical"]
                else None,
                "decision_status": item["verdict"],
                "decision_reason": item["reason"],
            }
        )
    return rows


def shadow_rows(decisions, entries, as_of):
    """One row per B filter rejection, including failed risk and unfilled attempts."""
    ledger = {
        t["decision"]: t for t in entries if t["portfolio"] == books.SHADOW and t["hypothetical"]
    }
    rows = []
    for d in decisions:
        shadow = d.get("shadow")
        if d["portfolio"] != "B" or not shadow:
            continue
        setup = d["setup"]
        trade = ledger.get(d["id"], {})
        plan = shadow.get("plan") or {}
        status = trade.get("status", "blocked" if shadow["blocked"] else "unrecorded")
        reason = shadow["blocked"] or trade.get("reason")
        if status == "waiting" and as_of >= trade["expiry"]:
            status, reason = "expired", "No timely executable quote"
        if status == "open" and as_of >= strategy.hours(d["session"])[1]:
            status, reason = "unresolved", "No executable exit recorded before the close"
        closed = status == "closed"
        fees = ROUND_TRIP_USD * (trade["entry_fx"] + trade["exit_fx"]) / 2 if closed else None
        mark_pnl = None
        if status in ("open", "unresolved") and trade.get("mark_fx"):
            mark_pnl = (
                trade["mark"] * trade["mark_fx"] - trade["entry"] * trade["entry_fx"]
            ) * trade["quantity"]
        checks = shadow["filters"]
        rows.append(
            {
                "id": d["id"],
                "session": d["session"],
                "at": d["at"],
                "bar_end": setup["bar_end"],
                "symbol": d["symbol"],
                "sector": setup["sector"],
                "filters": " · ".join(f["label"] for f in checks),
                "checks": checks,
                "status": status,
                "reason": reason,
                "equity_aud": shadow.get("equity_aud"),
                "signal_ask": setup["ask"],
                "planned_quantity": plan.get("quantity"),
                "planned_risk_aud": plan.get("risk_aud"),
                "quantity": trade.get("quantity"),
                "floor_override": trade.get("floor_override") if trade.get("quantity") else None,
                "risk_aud": text(trade.get("risk_aud")),
                "stop": setup["stop"],
                "target": setup["target"],
                "entry": text(trade.get("entry")),
                "entry_at": trade.get("entry_at"),
                "entry_fx": text(trade.get("entry_fx")),
                "mark": text(trade.get("mark")),
                "marked_at": trade.get("marked_at"),
                "mark_fx": text(trade.get("mark_fx")),
                "open_aud": text(mark_pnl),
                "exit": text(trade.get("exit")),
                "exit_at": trade.get("exit_at"),
                "exit_fx": text(trade.get("exit_fx")),
                "fees_aud": text(fees),
                "gross_aud": text(trade["net_aud"] + fees) if closed else None,
                "net_aud": text(trade["net_aud"]) if closed else None,
            }
        )
    return rows


def build(conn, start, end):
    current = db.control(conn)
    result = {
        "start": start,
        "end": end,
        "as_of": datetime.now(UTC),
        "account": current["account"],
        "profile": config.PROFILE,
        "version": VERSION,
        "books": [],
        "daily": [],
        "outcomes": [],
    }
    days = conn.execute(
        """SELECT * FROM experiment_days WHERE session BETWEEN %s AND %s ORDER BY session""",
        (start, end),
    ).fetchall()
    for day in days:
        window = strategy.hours(day["session"])
        day["complete"] = bool(
            window
            and result["as_of"] >= window[1]
            and day["last_seen"]
            and (window[1] - day["last_seen"]).total_seconds() <= 60
            and (day["opened"] - window[0]).total_seconds() <= 60
            and not day["interrupted"]
            and coverage(conn, day["mapping"], window)
        )
    result["decisions"] = conn.execute(
        """SELECT id,at,session,symbol,portfolio,verdict,reason,latency_ms,cost_usd::text,
        strategy,model,trace_id,run_id,
        CASE WHEN portfolio='C' THEN jsonb_path_query_first(nodes, '$[*] ? (@.label == "Analyst")')
        END AS analyst,
        CASE WHEN portfolio='B' AND evidence ? 'shadow' THEN evidence->'shadow' END AS shadow,
        CASE WHEN portfolio='B' AND evidence ? 'shadow' THEN jsonb_build_object(
          'stop', evidence->'stop','target', evidence->'target','ask', evidence->'ask',
          'sector',evidence->'sector','bar_end',evidence->'bar_end') END AS setup
        FROM decisions WHERE session BETWEEN %s AND %s ORDER BY at DESC""",
        (start, end),
    ).fetchall()
    entries = conn.execute(
        """SELECT v.*,d.at,d.verdict,d.run_id FROM virtual_trades v JOIN decisions d ON d.id=v.decision
         WHERE v.session BETWEEN %s AND %s ORDER BY d.at DESC""",
        (start, end),
    ).fetchall()
    result["shadow"] = shadow_rows(result["decisions"], entries, result["as_of"])
    entries = [r for r in entries if r["portfolio"] != books.SHADOW]
    result["reviews"] = forward_reviews(result["decisions"], entries)
    for decision in result["decisions"]:
        # Preserve the existing flat decisions export.
        for key in ("analyst", "shadow", "setup"):
            decision.pop(key, None)
    trades, charges = defaultdict(list), defaultdict(list)
    result["trades"] = []
    for t in entries:
        t.pop("mark_fx", None)
        t["fees_aud"] = (
            ROUND_TRIP_USD * (t["exit_fx"] + t["entry_fx"]) / 2 if t["status"] == "closed" else None
        )
        if not t["hypothetical"]:
            trades[(t["session"], t["portfolio"])].append(t)
        result["outcomes" if t["hypothetical"] else "trades"].append(
            {k: text(v) if isinstance(v, D) else v for k, v in t.items()}
        )
    result["usage"] = []
    for a in conn.execute(
        """SELECT *, (at AT TIME ZONE 'America/New_York')::date AS session FROM model_attempts
        WHERE (at AT TIME ZONE 'America/New_York')::date BETWEEN %s AND %s ORDER BY at DESC""",
        (start, end),
    ):
        charges[(a["session"], a["portfolio"])].append(a)
        result["usage"].append({k: text(v) if isinstance(v, D) else v for k, v in a.items()})
    for book in "ABCD":
        daily, stats = summary(days, trades, charges, book)
        result["books"].append(stats)
        result["daily"].extend(daily)
    pairs = (
        ("CB",)
        if days and all(day["settings"].get("forward") == "BC-v1" for day in days)
        else ("CB", "DC")
    )
    result["comparison"] = [compare(result["daily"], high, low) for high, low in pairs]
    result["reconciliation"] = reconcile(conn, start, end, current["account_digest"])
    result["executions"] = conn.execute(
        """SELECT f.execution_id,i.symbol,i.run_id,f.intent,f.at,f.leg,
        f.quantity::text,f.usd::text,f.commission::text,f.fx::text,
        i.candidate->>'ask' AS approved_ask, d.evidence->>'ask' AS decision_ask,
        d.evidence->>'spread_bps' AS spread_bps, v.entry::text AS simulated_entry,
        round(extract(epoch FROM f.at-d.at)*1000) AS delay_ms,
        CASE WHEN f.leg='entry' THEN (sum(f.quantity) FILTER (WHERE f.leg='entry')
          OVER (PARTITION BY f.intent)/i.quantity)::text END AS entry_fill_ratio,
        CASE WHEN f.leg='entry' THEN (f.usd/f.quantity - (i.candidate->>'ask')::numeric)::text END AS slippage_usd
        FROM paper_fills f JOIN paper_intents i ON f.intent=i.id JOIN paper_runs r ON i.run_id=r.id
        JOIN decisions d ON d.id=i.id LEFT JOIN virtual_trades v ON v.decision=i.id
        WHERE r.account_digest=%s AND r.session_date BETWEEN %s AND %s ORDER BY f.at DESC""",
        (current["account_digest"], start, end),
    ).fetchall()
    return result


def export(result, kind):
    output = io.StringIO()
    meta = {k: result[k] for k in ("version", "profile", "account", "start", "end", "as_of")}
    rows = result[kind]
    writer = csv.DictWriter(output, fieldnames=[*meta, *(rows[0].keys() if rows else [])])
    writer.writeheader()
    for item in rows:
        values = {**meta, **item}
        if kind == "shadow":
            values["checks"] = json.dumps(values["checks"], ensure_ascii=False)
        for key, v in values.items():
            if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")):
                try:
                    D(v)
                except ArithmeticError:
                    values[key] = "'" + v
        writer.writerow(values)
    return output.getvalue()
