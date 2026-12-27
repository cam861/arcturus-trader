"""Paper-only order supervisor. Call control mutations with the control row locked."""

import hashlib
import os
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4

from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from . import config, db, paper_wire, risk
from .paper_wire import reference
from .risk import ALLOCATION, NY, ZERO, Capacity, PaperError, instant, number, require

SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_runs (
    id uuid PRIMARY KEY, account_digest text NOT NULL, epoch bigint NOT NULL, mapping text NOT NULL,
    started timestamptz NOT NULL DEFAULT clock_timestamp(), session_date date NOT NULL,
    stopped timestamptz, reason text NOT NULL DEFAULT 'Owner started paper execution.',
    flattening boolean NOT NULL DEFAULT false, policy text NOT NULL DEFAULT 'aud-v1'
);
CREATE UNIQUE INDEX IF NOT EXISTS one_running ON paper_runs ((true)) WHERE stopped IS NULL;
CREATE TABLE IF NOT EXISTS paper_opening (
    account_digest text NOT NULL, day date NOT NULL, equity numeric NOT NULL,
    PRIMARY KEY(account_digest,day)
);
CREATE TABLE IF NOT EXISTS paper_intents (
    id uuid PRIMARY KEY, run_id uuid NOT NULL REFERENCES paper_runs, created timestamptz DEFAULT now(),
    symbol text NOT NULL, quantity integer NOT NULL CHECK(quantity > 0),
    risk_aud numeric NOT NULL, gross_aud numeric NOT NULL, candidate jsonb NOT NULL,
    status text NOT NULL DEFAULT 'reserved', held integer NOT NULL DEFAULT 0,
    protected integer NOT NULL DEFAULT 0, pending integer NOT NULL, legs jsonb NOT NULL DEFAULT '{}',
    last_sync timestamptz, problem text
);
ALTER TABLE paper_intents ADD COLUMN IF NOT EXISTS target_reached timestamptz;
CREATE UNIQUE INDEX IF NOT EXISTS paper_symbol_lock ON paper_intents (symbol)
    WHERE status NOT IN ('void','closed');
CREATE TABLE IF NOT EXISTS paper_actions (
    intent uuid NOT NULL REFERENCES paper_intents, kind text NOT NULL, at timestamptz NOT NULL DEFAULT clock_timestamp(),
    outcome text NOT NULL DEFAULT 'unknown', ids jsonb NOT NULL DEFAULT '{}', PRIMARY KEY(intent,kind)
);
CREATE TABLE IF NOT EXISTS paper_fills (
    execution_id text PRIMARY KEY, intent uuid NOT NULL REFERENCES paper_intents,
    leg text NOT NULL, quantity numeric NOT NULL, usd numeric NOT NULL, commission numeric,
    fx numeric NOT NULL, at timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, at timestamptz NOT NULL DEFAULT clock_timestamp(),
    intent uuid NOT NULL REFERENCES paper_intents, kind text NOT NULL, detail jsonb NOT NULL
);
"""


def _enabled():
    return config.PROFILE == "paper" and os.getenv("PAPER_EXECUTION") == "enabled"


def _active(conn):
    return conn.execute("""SELECT i.*,r.epoch,r.mapping,r.stopped,r.flattening,r.account_digest,
        r.session_date FROM paper_intents i JOIN paper_runs r ON i.run_id=r.id
        WHERE i.status NOT IN ('void','closed') ORDER BY i.created,i.id""").fetchall()


def _run(conn):
    return conn.execute("SELECT * FROM paper_runs ORDER BY started DESC LIMIT 1").fetchone()


def _event(conn, order, kind, **detail):
    conn.execute(
        "INSERT INTO paper_events(intent,kind,detail) VALUES (%s,%s,%s)",
        (order["id"], kind, Jsonb(detail)),
    )


def _today():
    return datetime.now(NY).date()


def _fresh(current):
    s = current.get("broker")
    require(
        current["broker_status"] == "connected" and current["worker_online"] and s,
        "Connect and reconcile IBKR first.",
    )
    require(
        s.get("account") == current["account"]
        and s.get("profile") == current["profile"]
        and current.get("account_digest"),
        "Broker identity mismatch.",
    )
    require(
        0 <= (datetime.now(UTC) - instant(s.get("synced_at"))).total_seconds() <= 35,
        "Broker snapshot is stale.",
    )
    return s


def _accounting(conn, current):
    """Accumulate losses per intent. Gains contribute to equity but never offset consumed limits."""
    s = current["broker"]
    fx = number(current.get("fx"))
    require(fx > 0 and s["currency"] in ("AUD", "USD"), "Broker FX or currency unavailable.")
    base = fx if s["currency"] == "USD" else D(1)
    today = _today()
    monday = today - timedelta(days=today.weekday())
    day_loss = week_loss = pnl = ZERO
    for row in conn.execute(
        """SELECT i.id, r.session_date,
        SUM(f.quantity) FILTER(WHERE f.leg='entry') AS bought,
        SUM((f.usd+f.commission)*f.fx) FILTER(WHERE f.leg='entry') AS cost,
        COALESCE(SUM(f.quantity) FILTER(WHERE f.leg!='entry'),0) AS sold,
        COALESCE(SUM((f.usd-f.commission)*f.fx) FILTER(WHERE f.leg!='entry'),0) AS proceeds,
        BOOL_OR(f.commission IS NULL) AS missing, i.held,i.symbol
        FROM paper_fills f JOIN paper_intents i ON i.id=f.intent JOIN paper_runs r ON r.id=i.run_id
        WHERE r.account_digest=%s GROUP BY i.id,r.session_date""",
        (current["account_digest"],),
    ):
        require(
            not row["missing"] and row["bought"] and row["bought"] >= row["sold"],
            "Incomplete executions or commissions. Reconcile IBKR.",
        )
        avg = row["cost"] / row["bought"]
        realised = row["proceeds"] - avg * row["sold"]
        pnl += realised
        if row["session_date"] >= monday:
            week_loss += max(ZERO, -realised)
        if row["session_date"] == today:
            day_loss += max(ZERO, -realised)
        if row["held"]:
            positions = [p for p in s["positions"] if p["symbol"] == row["symbol"]]
            require(len(positions) == 1, "Missing position mark.")
            pnl += (number(positions[0]["market_price"]) * fx - avg) * row["held"]
    equity = min(ALLOCATION, ALLOCATION + pnl, number(s["net_liquidation"]) * base)
    require(equity > 0, "No available allocation.")
    return equity, day_loss, week_loss, base, fx


def _openings(conn, current, equity):
    today = _today()
    rows = conn.execute(
        """SELECT day,equity FROM paper_opening WHERE account_digest=%s
        AND day BETWEEN %s AND %s ORDER BY day""",
        (current["account_digest"], today - timedelta(days=today.weekday()), today),
    ).fetchall()
    return (
        rows[-1]["equity"] if rows and rows[-1]["day"] == today else equity,
        rows[0]["equity"] if rows else equity,
    )


def _risk_totals(active, fx=None):
    pending = opened = ZERO
    for order in active:
        original = number(order["candidate"]["fx"])
        rate = max(original, number(fx)) if fx else original
        fees = risk.ROUND_TRIP_USD * rate
        unit = (order["risk_aud"] * rate / original - fees) / order["quantity"]
        # A partial cancellation never prorates away the one fixed fee allowance.
        if order["held"]:
            opened += order["held"] * unit + fees
        if order["pending"]:
            pending += order["pending"] * unit + (ZERO if order["held"] else fees)
    return pending, opened


def _confirmation(current, active):
    if active and current.get("account") and not any(r["problem"] for r in active):
        labels = [f"{r['symbol']} {r['held']} (+{r['pending']} pending)" for r in active]
        return f"FLATTEN {current['account']} " + ", ".join(labels)
    return None


def snapshot(conn):
    current = db.control(conn)
    active, run = _active(conn), _run(conn)
    reserved, opened = _risk_totals(active, current.get("fx"))
    equity = day = week = None
    if current.get("broker"):
        try:
            equity, day, week = map(str, _accounting(conn, current)[:3])
        except PaperError:
            pass
    return {
        "enabled": _enabled(),
        "running": bool(run and not run["stopped"]),
        "run_id": str(run["id"]) if run else None,
        "mapping": run["mapping"] if run else None,
        "reason": run["reason"] if run else "Entries inhibited.",
        "flattening": any(r["flattening"] for r in active),
        "confirmation": _confirmation(current, active),
        "equity_aud": equity,
        "day_loss_aud": day,
        "week_loss_aud": week,
        "reserved_aud": str(reserved),
        "open_risk_aud": str(opened),
        "intents": [
            {
                "id": str(r["id"]),
                "symbol": r["symbol"],
                "quantity": r["quantity"],
                "held": r["held"],
                "protected": r["protected"],
                "status": r["status"],
                "risk_aud": str(r["risk_aud"]),
                "entry": r["candidate"]["ask"],
                "stop": r["candidate"]["stop"],
                "sector": r["candidate"]["sector"],
                "problem": r["problem"],
            }
            for r in active
        ],
    }


def can_disconnect(conn):
    run = _run(conn)
    return (not run or run["stopped"] is not None) and not _active(conn)


def _gate(conn, current, mapping):
    from . import engine

    require(_enabled() and current["profile"] == "paper", "Paper execution is disabled.")
    _fresh(current)
    require((current.get("store") or {}).get("ready"), "Shared storage unavailable.")
    reasons = engine.ready(conn, mapping)
    require(not reasons, "; ".join(reasons))


def _loss_limits(conn, current):
    equity, day, week, _, fx = _accounting(conn, current)
    day_open, week_open = _openings(conn, current, equity)
    used = sum(_risk_totals(_active(conn), fx))
    for opening, loss, rate in ((day_open, day, risk.DAY_RATE), (week_open, week, risk.WEEK_RATE)):
        require(
            equity > opening * (1 - rate) and loss + used < opening * rate,
            "Loss allowance exhausted. Entries inhibited.",
        )
    return equity


def start(conn, current, mapping):
    _gate(conn, current, mapping)
    require(can_disconnect(conn), "Stop and resolve previous paper exposure before starting.")
    left = risk.minutes_to_close(datetime.now(UTC))
    require(left and left > 30, "No remaining paper entry window today.")
    equity = _loss_limits(conn, current)
    conn.execute(
        """INSERT INTO paper_opening VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
        (current["account_digest"], _today(), equity),
    )
    conn.execute(
        """INSERT INTO paper_runs (id,account_digest,epoch,mapping,session_date)
         VALUES (%s,%s,%s,%s,%s)""",
        (uuid4(), current["account_digest"], current["epoch"], mapping, _today()),
    )


def stop(conn, reason):
    changed = conn.execute(
        """UPDATE paper_runs SET stopped=clock_timestamp(), reason=%s
        WHERE stopped IS NULL""",
        (reason,),
    ).rowcount
    conn.execute("UPDATE paper_intents SET status='void',pending=0 WHERE status='reserved'")
    if changed:
        conn.execute("UPDATE control SET version=version+1")
        db.audit(conn, "paper.stop", reason)


def flatten(conn, current, confirmation):
    require(_enabled() and current["profile"] == "paper", "Paper execution is disabled.")
    _fresh(current)
    active = _active(conn)
    require(
        confirmation and confirmation == _confirmation(current, active),
        "Confirm the exact masked account and current exposure.",
    )
    require(
        all(r["account_digest"] == current["account_digest"] for r in active), "Account mismatch."
    )
    stop(conn, "Flatten requested.")
    conn.execute(
        "UPDATE paper_runs SET flattening=true WHERE id=ANY(%s)", ([r["run_id"] for r in active],)
    )


def _capacity(conn, current, candidate, exclude=None):
    s = _fresh(current)
    equity, day, week, base, fx = _accounting(conn, current)
    require(fx == number(candidate.get("fx")), "FX changed. Re-evaluate the signal.")
    active = [r for r in _active(conn) if r["id"] != exclude]
    require(
        all(
            r["status"] in ("protected", "working", "reserved")
            and r["account_digest"] == current["account_digest"]
            for r in active
        ),
        "Unreconciled paper intents.",
    )
    own_ids = {leg["id"] for r in active for leg in r["legs"].values()}
    require(
        all(o["order_id"] in own_ids or _terminal(o["status"]) for o in s["orders"]),
        "Unattributed working orders. Reconcile first.",
    )
    sectors = dict(
        pair.split(":", 1) for pair in os.getenv("SECTORS", "").split(",") if ":" in pair
    )
    sector = candidate["sector"]
    require(sectors.get(candidate["symbol"]) == sector, "Unverified sector.")
    gross = same_sector = ZERO
    symbols = set()
    for p in s["positions"]:
        symbol = p["symbol"]
        require(
            symbol in sectors
            and sectors[symbol].strip().lower() not in ("", "unknown", "n/a", "none")
            and p["currency"] == "USD"
            and number(p["quantity"]) > 0,
            "External exposure lacks verified sector, currency or direction.",
        )
        symbols.add(symbol)
        value = abs(number(p["market_value"])) * fx
        gross += value
        if sectors[symbol].casefold() == sector.casefold():
            same_sector += value
    for r in active:
        symbols.add(r["symbol"])
        value = r["gross_aud"] * r["pending"] / r["quantity"]
        gross += value
        if r["candidate"]["sector"].casefold() == sector.casefold():
            same_sector += value
    require(candidate["symbol"] not in symbols, "Existing exposure in symbol.")
    day_open, week_open = _openings(conn, current, equity)
    power = min(number(s["buying_power"]), number(s["available_funds"])) * base
    return Capacity(
        equity,
        power,
        day_open,
        week_open,
        day,
        week,
        sum(_risk_totals(active, fx)),
        gross,
        same_sector,
        len(symbols),
    )


def preview(conn, current, candidate):
    risk.check_quote(candidate, datetime.now(UTC))
    return risk.size(
        _capacity(conn, current, candidate),
        number(candidate["ask"]),
        number(candidate["stop"]),
        number(candidate["fx"]),
    )


def _entry_gate(conn, current, candidate):
    _gate(conn, current, candidate["mapping"])
    run = _run(conn)
    require(
        run
        and not run["stopped"]
        and str(run["id"]) == candidate["run_id"]
        and run["epoch"] == current["epoch"]
        and run["mapping"] == candidate["mapping"]
        and run["account_digest"] == current["account_digest"]
        and run["session_date"] == _today(),
        "Run stopped or superseded.",
    )
    risk.entry_window(datetime.now(UTC))
    risk.check_quote(candidate, datetime.now(UTC))


def reserve(conn, current, candidate):
    current = db.control(conn, lock=True)
    _entry_gate(conn, current, candidate)
    require(re.fullmatch(r"[1-9][0-9]{0,11}", str(candidate["conid"])), "Invalid contract ID.")
    plan = preview(conn, current, candidate)
    row = conn.execute(
        """INSERT INTO paper_intents
        (id,run_id,symbol,quantity,pending,risk_aud,gross_aud,candidate)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
        (
            UUID(candidate["id"]),
            candidate["run_id"],
            candidate["symbol"],
            plan["quantity"],
            plan["quantity"],
            plan["risk_aud"],
            plan["gross_aud"],
            Jsonb(candidate),
        ),
    ).fetchone()
    require(row, "Duplicate signal or existing exposure.")
    _event(conn, row, "reserved", **plan)
    return plan


def _terminal(status):
    # "Inactive", PendingCancel and unknown states need broker verification.
    return str(status).lower() in ("filled", "cancelled", "apicancelled", "canceled")


def _whole(value):
    amount = number(value)
    require(amount >= 0 and amount == int(amount), "Ambiguous whole-share quantity.")
    return int(amount)


def _assert_account(current, account):
    from .accounts import valid_account

    require(
        _enabled()
        and current["profile"] == "paper"
        and valid_account(account, "paper")
        and current["account_digest"] == hashlib.sha256(account.encode()).hexdigest(),
        "Paper account verification failed.",
    )


def _actions(conn, order):
    return {
        a["kind"]: a
        for a in conn.execute("SELECT * FROM paper_actions WHERE intent=%s", (order["id"],))
    }


def _find_leg(order, row, ids):
    possible = [
        name
        for name in ("entry", "stop", "exit")
        if row.get("client_ref") == reference(order["id"], name)
        or (ids.get(name) and ids[name] == row.get("order_id"))
    ]
    if not possible:
        return None
    require(
        len(possible) == 1 and row.get("symbol") == order["symbol"], "Conflicting order identity."
    )
    leg = possible[0]
    require(
        row.get("side") in (("BUY", "B") if leg == "entry" else ("SELL", "S")),
        "Broker side differs from intent.",
    )
    if row.get("conid"):
        require(str(row["conid"]) == str(order["candidate"]["conid"]), "Broker contract mismatch.")
    if row.get("client_ref"):
        require(
            row["client_ref"] == reference(order["id"], leg),
            "Broker reference differs from intent.",
        )
    if ids.get(leg) and row.get("order_id"):
        require(ids[leg] == row["order_id"], "Conflicting broker ID.")
    return leg


def _capture_legs(order, snapshot, ids):
    legs = dict(order["legs"])
    seen = set()
    for item in snapshot["orders"]:
        name = _find_leg(order, item, ids)
        if not name:
            continue
        require(
            name not in seen and re.fullmatch(r"[0-9]+", item.get("order_id") or ""),
            "Duplicate or invalid order ID.",
        )
        seen.add(name)
        ids[name] = item["order_id"]
        filled = _whole(item["filled"])
        require(
            legs.get(name, {}).get("filled", 0) <= filled <= order["quantity"],
            "Out-of-order or oversized fill.",
        )
        remaining = 0 if _terminal(item["status"]) else _whole(item["remaining"])
        require(filled + remaining <= order["quantity"], "Broker quantity exceeds intent.")
        if name == "entry" and not _terminal(item["status"]):
            require(filled + remaining == order["quantity"], "Entry quantity changed.")
        legs[name] = {
            "id": ids[name],
            "filled": filled,
            "remaining": remaining,
            "status": item["status"],
            "price": item.get("stop_price"),
            "type": item.get("type"),
        }
    return legs, seen


def _capture_fills(conn, order, current, ids):
    for trade in current["broker"]["fills"]:
        name = _find_leg(order, trade, ids)
        if not name:
            continue
        qty = _whole(trade["quantity"])
        require(
            qty > 0 and trade["currency"] == "USD" and trade["execution_id"],
            "Missing execution details.",
        )
        fee = number(trade["commission"]) if trade["commission"] is not None else None
        row = conn.execute(
            """INSERT INTO paper_fills
            (execution_id,intent,leg,quantity,usd,commission,fx,at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(execution_id) DO UPDATE SET commission=COALESCE(paper_fills.commission,excluded.commission)
            WHERE paper_fills.intent=excluded.intent AND paper_fills.leg=excluded.leg
                AND paper_fills.quantity=excluded.quantity AND paper_fills.usd=excluded.usd
            RETURNING execution_id""",
            (
                trade["execution_id"],
                order["id"],
                name,
                qty,
                number(trade["price"]) * qty,
                fee,
                number(current.get("fx") or order["candidate"]["fx"]),
                instant(trade["time"]),
            ),
        ).fetchone()
        require(row, "Execution correction needs manual review.")
    return {
        r["leg"]: r["qty"]
        for r in conn.execute(
            """SELECT leg,SUM(quantity) AS qty
        FROM paper_fills WHERE intent=%s GROUP BY leg""",
            (order["id"],),
        )
    }


def _review(conn, current, order, synced):
    actions = _actions(conn, order)
    if not actions or synced <= max(action["at"] for action in actions.values()):
        return
    ids = {key: leg["id"] for key, leg in order["legs"].items()}
    for action in actions.values():
        ids.update(action["ids"])
    s = current["broker"]
    legs, seen = _capture_legs(order, s, ids)
    # Preserve a positively identified pending parent even if its child or a fill is
    # absent. Stop can cancel that Buy without guessing ownership of any Sell.
    if "entry" in seen and not _terminal(legs["entry"]["status"]):
        conn.execute(
            """UPDATE paper_intents SET legs=%s, pending=%s, last_sync=%s WHERE id=%s""",
            (Jsonb(legs), legs["entry"]["remaining"], synced, order["id"]),
        )
    for name, leg in legs.items():
        require(name in seen or _terminal(leg["status"]), "Working order missing. Inspect IBKR.")
    totals = _capture_fills(conn, order, current, ids)
    require("entry" in legs and "stop" in legs, "Bracket not confirmed. Inspect IBKR immediately.")
    require(
        "exit" not in actions or "exit" in legs, "Exit not confirmed. Check IBKR before acting."
    )
    held = legs["entry"]["filled"] - sum(
        leg["filled"] for key, leg in legs.items() if key != "entry"
    )
    pending = legs["entry"]["remaining"]
    actual = sum(number(p["quantity"]) for p in s["positions"] if p["symbol"] == order["symbol"])
    require(held >= 0 and actual == held, "Position mismatch. Ownership unresolved.")
    own_ids = set(ids.values())
    require(
        all(
            o["symbol"] != order["symbol"] or o["order_id"] in own_ids or _terminal(o["status"])
            for o in s["orders"]
        ),
        "External order on strategy symbol. Inspect IBKR.",
    )
    stop_leg = legs["stop"]
    valid = (
        stop_leg["status"] in ("Submitted", "PreSubmitted")
        and str(stop_leg["type"]).upper() in ("STP", "STOP")
        and stop_leg["price"] is not None
        and number(stop_leg["price"]) == number(order["candidate"]["stop"])
        and stop_leg["remaining"] == held
    )
    protected = held if valid else 0
    complete = set(totals) <= set(legs) and all(
        totals.get(k, 0) == leg["filled"] for k, leg in legs.items()
    )
    fees_pending = conn.execute(
        """SELECT 1 FROM paper_fills WHERE intent=%s
            AND commission IS NULL LIMIT 1""",
        (order["id"],),
    ).fetchone()
    if fees_pending:
        complete = False
    done = all(_terminal(leg["status"]) for leg in legs.values())
    exiting = "exit" in actions or "cancel_stop" in actions
    problem = None
    if not held and done and complete:
        status = "closed"
    elif exiting:
        status = "exiting"
        if "exit" in legs and _terminal(legs["exit"]["status"]) and held:
            problem = "Residual exposure after exit. Inspect IBKR immediately."
    elif held and not valid:
        status = "gap"
        problem = "Protective gap. Cancelling remaining entry and requesting controlled exit."
    elif held:
        status = "protected"
    else:
        status = "working"
        if pending and _terminal(stop_leg["status"]):
            problem = "Protective order unavailable. Cancelling entry."
    if not complete:
        problem = problem or "Execution quantities or commissions unresolved."
    for kind in ("cancel_entry", "cancel_stop"):
        if (
            kind in actions
            and synced - actions[kind]["at"] > timedelta(seconds=20)
            and not _terminal(legs[kind.removeprefix("cancel_")]["status"])
        ):
            problem = "Cancellation still unconfirmed. Inspect IBKR immediately."
    if problem:
        stop(conn, problem)
        if problem != order["problem"]:
            db.audit(conn, "paper.incident", problem)
    if legs != order["legs"] or status != order["status"] or problem != order["problem"]:
        _event(
            conn,
            order,
            "reconciled",
            legs=legs,
            status=status,
            held=held,
            protected=protected,
            pending=pending,
            problem=problem,
        )
        conn.execute("UPDATE control SET version=version+1")
    conn.execute(
        """UPDATE paper_intents SET legs=%s,held=%s,pending=%s,protected=%s,
        last_sync=%s,status=%s,problem=%s WHERE id=%s""",
        (Jsonb(legs), held, pending, protected, synced, status, problem, order["id"]),
    )


def _incident(conn, order, reason):
    stop(conn, reason)
    if order["problem"] != reason:
        db.audit(conn, "paper.incident", reason)
        _event(conn, order, "incident", reason=reason)
        conn.execute("UPDATE control SET version=version+1")
    conn.execute(
        """UPDATE paper_intents SET status='unresolved',protected=0,problem=%s
                    WHERE id=%s""",
        (reason, order["id"]),
    )


def reconcile(conn, current):
    if current["profile"] != "paper" or not current.get("broker"):
        return
    synced = instant(current["broker"]["synced_at"])
    # Revisit recently closed intents if a later execution is reported after cancellation.
    rows = conn.execute(
        """SELECT i.*,r.account_digest FROM paper_intents i JOIN paper_runs r
        ON i.run_id=r.id WHERE i.status NOT IN ('void','reserved')
        AND (i.status!='closed' OR r.session_date=%s)""",
        (_today(),),
    ).fetchall()
    for order in rows:
        if order["last_sync"] and synced <= order["last_sync"]:
            continue
        if order["status"] == "closed":
            known = {leg["id"] for leg in order["legs"].values()}
            increased = any(
                o["order_id"] in known
                and any(
                    leg["id"] == o["order_id"] and number(o["filled"] or 0) > leg["filled"]
                    for leg in order["legs"].values()
                )
                for o in current["broker"]["orders"]
            )
            incoming = {
                trade["execution_id"]
                for trade in current["broker"]["fills"]
                if trade.get("order_id") in known
                or trade.get("client_ref") in {reference(order["id"], leg) for leg in order["legs"]}
            }
            if not increased and not incoming:
                continue
            if not increased and incoming <= {
                row["execution_id"]
                for row in conn.execute(
                    "SELECT execution_id FROM paper_fills WHERE intent=%s", (order["id"],)
                )
            }:
                continue
        try:
            require(
                order["account_digest"] == current["account_digest"], "Unresolved account mismatch."
            )
            _review(conn, current, order, synced)
        except PaperError as error:
            _incident(conn, order, str(error))
    run = _run(conn)
    if run and not run["stopped"]:
        try:
            _loss_limits(conn, current)
        except PaperError as error:
            stop(conn, str(error))


def _followup(status, parent_status, stop_status, held, *, halted, flattening, exit_seen):
    """Order policy on verified facts. Missing reports can never authorise a Sell."""
    if status == "dispatching" or not parent_status or exit_seen:
        return None
    if not _terminal(parent_status):
        return "cancel_entry" if halted or flattening or status == "gap" else None
    if status == "unresolved" or not stop_status:
        return None
    if not held or flattening or status in ("gap", "exiting"):
        if not _terminal(stop_status):
            return "cancel_stop"
        if held > 0:
            return "exit"
    return None


def _plan(order):
    if order["status"] == "reserved":
        return "entry" if not order["stopped"] and not order["flattening"] else None
    legs = order["legs"]
    return _followup(
        order["status"],
        legs.get("entry", {}).get("status"),
        legs.get("stop", {}).get("status"),
        order["held"],
        halted=bool(
            order["stopped"]
            or order["problem"]
            or datetime.now(UTC) >= instant(order["candidate"]["expires_at"])
        ),
        flattening=bool(order["flattening"] or order["target_reached"]),
        exit_seen="exit" in legs,
    )


def _fence(conn, current, account):
    _assert_account(current, account)
    _fresh(current)
    # Must use the exact session which acquired the worker's single-writer lock.
    require(
        conn.execute("""SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
        AND locktype='advisory' AND classid=0 AND objid=8101 AND objsubid=1
        AND mode='ExclusiveLock' AND granted""").fetchone(),
        "Writer lease lost.",
    )


def _dispatch_check(conn, current, order, kind):
    from . import engine

    require(order and order["account_digest"] == current["account_digest"], "Paper intent changed.")
    if kind != "entry":
        require(
            _plan(order) == kind and order["last_sync"] == instant(current["broker"]["synced_at"]),
            "Reconcile before acting on this exposure.",
        )
        return
    candidate = order["candidate"]
    _entry_gate(conn, current, candidate)
    require(
        conn.execute(
            """SELECT 1 FROM decisions WHERE id=%s AND run_id=%s AND portfolio='C'
        AND verdict='accepted' AND symbol=%s AND session=%s""",
            (order["id"], order["run_id"], order["symbol"], _today()),
        ).fetchone(),
        "Missing accepted portfolio C decision.",
    )
    require(order["status"] in ("reserved", "dispatching"), "Intent already dispatched.")
    quote = engine.quote(conn, order["symbol"])
    require(
        quote and str(quote["conid"]) == str(candidate["conid"]), "Quote or contract unavailable."
    )
    risk.check_quote({**candidate, **quote}, datetime.now(UTC))
    ask, bid = number(quote["ask"]), number(quote["bid"])
    require(
        ask <= number(candidate["ask"]) and (ask - bid) * 10000 <= 15 * ask, "Entry price moved."
    )
    cap = _capacity(conn, current, candidate, exclude=order["id"])
    plan = risk.size(
        cap, number(candidate["ask"]), number(candidate["stop"]), number(candidate["fx"])
    )
    require(order["quantity"] <= plan["quantity"], "Reserved quantity exceeds current capacity.")
    risk.check_quote(candidate, datetime.now(UTC))
    risk.check_quote({**candidate, **quote}, datetime.now(UTC))


def _find_active(conn, identifier):
    return next((r for r in _active(conn) if r["id"] == identifier), None)


def _dispatch(conn, account, identifier, kind):
    attempted = False
    try:
        with paper_wire.prepare(account) as wire:
            with conn.transaction():
                current = db.control(conn, lock=True)
                _fence(conn, current, account)
                order = _find_active(conn, identifier)
                _dispatch_check(conn, current, order, kind)
                inserted = conn.execute(
                    """INSERT INTO paper_actions(intent,kind)
                    VALUES (%s,%s) ON CONFLICT DO NOTHING""",
                    (identifier, kind),
                ).rowcount
                if not inserted:
                    return
                if kind == "entry":
                    conn.execute(
                        "UPDATE paper_intents SET status='dispatching' WHERE id=%s", (identifier,)
                    )
                _event(conn, order, "dispatching", action=kind)
            # A crash after this commit is ambiguous. Never replay the mutation.
            with conn.transaction():
                current = db.control(conn, lock=True)
                _fence(conn, current, account)
                order = _find_active(conn, identifier)
                _dispatch_check(conn, current, order, kind)
                method, path, payload = paper_wire.request(account, order, kind)
                attempted = True
                wire.request(
                    method,
                    path,
                    payload,
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "User-Agent": "ArcturusTrader/0.1.0",
                    },
                )
            ids = paper_wire.acknowledgement(wire, order, kind)
        with conn.transaction():
            db.control(conn, lock=True)
            conn.execute(
                """UPDATE paper_actions SET outcome='acknowledged',ids=%s
                WHERE intent=%s AND kind=%s""",
                (Jsonb(ids), identifier, kind),
            )
            _event(conn, order, "acknowledged", action=kind, ids=ids)
            db.audit(conn, "paper.request", f"{kind} acknowledged. Awaiting IBKR reconciliation.")
    except Exception as exc:  # noqa: BLE001 - transport errors must leave a durable stop
        # Avoid logging URLs, broker payloads or account IDs. A send error is not a rejection.
        with conn.transaction():
            db.control(conn, lock=True)
            order = _find_active(conn, identifier)
            if order is None:
                return
            if attempted:
                _incident(
                    conn, order, "Unknown paper response. Inspect IBKR and reconcile. No retry."
                )
            else:
                reason = str(exc) if isinstance(exc, PaperError) else "Paper preflight failed."
                if kind == "entry":
                    conn.execute(
                        """UPDATE paper_intents SET status='void',pending=0,problem=%s
                        WHERE id=%s""",
                        (reason, identifier),
                    )
                    _event(conn, order, "inhibited", reason=reason)
                    db.audit(conn, "paper.inhibited", reason)
                    if not isinstance(exc, PaperError):
                        stop(conn, reason)
                else:
                    # No bytes sent. Re-evaluate from the next complete observation.
                    conn.execute(
                        "DELETE FROM paper_actions WHERE intent=%s AND kind=%s AND outcome='unknown'",
                        (identifier, kind),
                    )
                    _incident(conn, order, reason)


def _manage_clock(conn, run, active):
    if not active and (not run or run["stopped"]):
        return
    left = risk.minutes_to_close(datetime.now(UTC))
    rollover = any(r["session_date"] != _today() for r in active)
    if run and (run["session_date"] != _today() or left is None or left <= 30):
        stop(conn, "Paper entry window closed.")
    if active and (rollover or left is None or left <= 10):
        ids = [r["run_id"] for r in active if not r["flattening"]]
        if ids:
            conn.execute("UPDATE paper_runs SET flattening=true WHERE id=ANY(%s)", (ids,))
            db.audit(conn, "paper.flatten", "Session ending. Requesting paper exits.")
        if rollover or left is None or left <= 5:
            conn.execute("""INSERT INTO events(action,detail)
                 SELECT 'paper.overdue','Exposure unresolved near close. Inspect IBKR immediately.'
                 WHERE NOT EXISTS (SELECT 1 FROM events WHERE action='paper.overdue'
                     AND at>now()-interval '5 minutes')""")


def tick(guard, account):
    """On the elected worker connection, dispatch at most one command per tick."""
    require(
        guard.info.transaction_status == TransactionStatus.IDLE,
        "Dispatch requires an independent worker transaction.",
    )
    with guard.transaction():
        current = db.control(guard, lock=True)
        run = _run(guard)
        active = _active(guard)
        if not active and (not run or run["stopped"]):
            return
        _manage_clock(guard, run, active)
        try:
            _fence(guard, current, account)
        except PaperError as exc:
            stop(guard, str(exc))
            return
        if (
            run
            and not run["stopped"]
            and (current["epoch"] != run["epoch"] or not (current["store"] or {}).get("ready"))
        ):
            stop(guard, "Worker epoch or storage changed.")
        if run and not run["stopped"]:
            from . import engine

            # Revoke pending exposure on lost data qualification. Exit management
            # never depends on AI availability, feed freshness or entry permissions.
            state = guard.execute("""SELECT f.mapping,f.status,f.updated,r.report->>'status' AS review,r.at
                FROM feed_state f LEFT JOIN LATERAL (SELECT report,at FROM feed_reviews
                    WHERE mapping=f.mapping ORDER BY at DESC LIMIT 1) r ON true""").fetchone()
            now = datetime.now(UTC)
            if (
                not state
                or state["mapping"] != run["mapping"]
                or state["review"] != "Pass"
                or state["status"] != "streaming"
                or state["at"] < now - timedelta(minutes=30)
                or state["updated"] < now - timedelta(seconds=10)
                or engine.REVIEWED != run["mapping"]
            ):
                stop(guard, "Market data or reviewed mapping expired.")
        for order in sorted(_active(guard), key=lambda r: r["status"] == "reserved"):
            kind = _plan(order)
            if (
                kind
                and kind != "entry"
                and order["last_sync"] != instant(current["broker"]["synced_at"])
            ):
                continue
            if kind and kind not in _actions(guard, order):
                if order["account_digest"] != current["account_digest"]:
                    _incident(guard, order, "Paper account mismatch. Inspect the original account.")
                    continue
                identifier = order["id"]
                break
        else:
            # Protective actions and entry cancellation always take priority. A target
            # crossing is durable so a reconnect cannot strand a half-finished unwind.
            from . import engine

            for order in active:
                if (
                    order["status"] != "protected"
                    or order["problem"]
                    or order["target_reached"]
                    or order["account_digest"] != current["account_digest"]
                    or not order["candidate"].get("target")
                ):
                    continue
                quote = engine.quote(guard, order["symbol"])
                if (
                    quote
                    and str(quote["conid"]) == str(order["candidate"]["conid"])
                    and number(quote["bid"]) >= number(order["candidate"]["target"])
                ):
                    guard.execute(
                        "UPDATE paper_intents SET target_reached=clock_timestamp() WHERE id=%s",
                        (order["id"],),
                    )
                    _event(guard, order, "target", quote=quote)
            return
    _dispatch(guard, account, identifier, kind)
