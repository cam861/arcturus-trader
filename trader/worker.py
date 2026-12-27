"""Independent broker and disk loops. Neither holds a transaction during provider I/O."""

import hashlib
import time
from datetime import date
from threading import Thread

from psycopg.types.json import Jsonb

from . import (
    alerts,
    analyst,
    broker,
    config,
    db,
    engine,
    feed,
    history,
    library,
    paper,
    strategy,
)
from .telemetry import operation


def observe(account, epoch, *, connect):
    try:
        with operation("ibkr.observe"):
            result = broker.observe(
                config.GATEWAY, account, config.PROFILE, config.PIN, connect=connect
            )
        error = None
    except broker.BrokerError as exc:
        error = str(exc)
    except Exception:  # noqa: BLE001 - redact all provider failures at the worker boundary
        error = "IBKR observation failed. Check gateway and reconnect."

    with db.connect() as conn:
        state = db.control(conn, lock=True)
        # A late response must never revive a disconnected or superseded session.
        if epoch != state["epoch"]:
            return
        conn.execute("UPDATE control SET refresh_requested=false")
        if error:
            conn.execute(
                "UPDATE control SET broker_status='error', broker_error=%s, broker=NULL,fx=NULL",
                (error,),
            )
            paper.stop(conn, "Broker state unavailable. Inspect IBKR.")
            db.audit(conn, "broker.error", error)
        else:
            conn.execute(
                "INSERT INTO observations(snapshot,account_digest) VALUES(%s,%s)",
                (Jsonb(result), state["account_digest"]),
            )
            conn.execute(
                "UPDATE control SET broker_status='connected', broker_error=NULL, broker=%s,fx=%s",
                (Jsonb(result), strategy.fx_rate(result)),
            )
            paper.reconcile(conn, db.control(conn))
            if state["broker_status"] != "connected":
                db.audit(
                    conn, "broker.connected", "Allowlisted IBKR account verified and reconciled."
                )


def monitor(account):
    last = 0
    while True:
        time.sleep(0.5)
        with db.connect() as conn:
            state = db.control(conn)
            idle = paper.can_disconnect(conn)
        status = state["broker_status"]
        if status in ("connected", "connecting") or (status == "error" and not idle):
            period = (
                20
                if status == "error"
                or (idle and status == "connected" and not state["refresh_requested"])
                else 6
            )
            if time.monotonic() - last >= period:
                last = time.monotonic()
                observe(account, state["epoch"], connect=idle and status == "connecting")


def supervised(target, *args):
    while True:
        try:
            target(*args)
            return
        except Exception as exc:  # noqa: BLE001 - Never log raw provider data.
            with db.connect() as conn:
                db.control(conn, lock=True)
                paper.stop(conn, "Subsystem unavailable. Inspect the journal.")
                db.audit(
                    conn,
                    "engine.error",
                    f"{target.__module__}.{target.__name__} interrupted ({type(exc).__name__}). Restarting.",
                )
            time.sleep(10)


def store_loop():
    while True:
        store = history.status(config.ROOT, config.STORE_ID)
        with db.connect() as conn:
            state = db.control(conn, lock=True)
            if not store["ready"]:
                paper.stop(conn, "Shared store unavailable.")
                if (state["store"] or {}).get("ready"):
                    db.audit(conn, "storage.unavailable", store["message"])
            conn.execute("UPDATE control SET store=%s,store_checked=now()", (Jsonb(store),))
        time.sleep(15)


def broker_loop():
    account = config.secret("ibkr_account")
    key = config.secret("massive_key")
    masked = "••••" + account[-4:] if len(account) >= 7 else None
    with db.connect() as guard:
        if not guard.execute("SELECT pg_try_advisory_lock(8101) AS owned").fetchone()["owned"]:
            raise RuntimeError("An observation worker is already running")
        db.control(guard, lock=True)
        paper.stop(guard, "Worker restarted. Reconcile before starting.")
        idle = paper.can_disconnect(guard)
        guard.execute(
            """UPDATE control SET account=%s,account_digest=%s,broker_status=%s,
            broker=NULL,fx=NULL,broker_error=NULL,epoch=epoch+1,version=version+1,
            massive_configured=%s,store=NULL,heartbeat=now(),analyst_key=%s,scan_at=NULL,scanner='[]'""",
            (
                masked,
                hashlib.sha256(account.encode()).hexdigest() if account else None,
                "disconnected" if idle else "connecting",
                bool(key),
                analyst.ENABLED and bool(config.secret("openai_key")),
            ),
        )
        guard.execute("UPDATE jobs SET status='queued' WHERE status='running'")
        db.audit(guard, "worker.ready", "Entries inhibited. Connect or reconcile before Start.")
        guard.commit()
        for target, args in [
            (monitor, (account,)),
            (store_loop, ()),
            (history_loop, (key,)),
            (library.ticker_loop, (key,)),
            (feed.run, ()),
            (engine.run, ()),
            (engine.simulate, ()),
            (alerts.run, ()),
        ]:
            Thread(
                target=supervised, args=(target, *args), daemon=True, name=target.__name__
            ).start()
        heartbeat = 0
        while True:
            if time.monotonic() >= heartbeat:
                with guard.transaction():
                    guard.execute("UPDATE control SET heartbeat=now()")
                    state = db.control(guard)
                    if (
                        state["store_checked"]
                        and (state["heartbeat"] - state["store_checked"]).total_seconds() > 65
                    ):
                        paper.stop(guard, "Storage health check overdue.")
                heartbeat = time.monotonic() + 2
            paper.tick(guard, account)
            time.sleep(0.5)


def reporter(job):
    """Journal download progress at most once a second."""
    last = 0

    def report(done, total):
        nonlocal last
        if done < total and time.monotonic() - last < 1:
            return
        last = time.monotonic()
        with db.connect() as conn:
            conn.execute(
                "UPDATE jobs SET progress=%s WHERE id=%s",
                (Jsonb({"done": done, "total": total}), job),
            )

    return report


def index_library(dataset=None, manifest=None):
    """Index one new range, or everything on the drive when no range is given."""
    manifests = None
    if manifest:
        with db.connect() as conn:
            held = library.find(conn, *dataset)
        manifests = [manifest] + ([held["manifest"]] if held else [])
    entries = history.catalogue(config.ROOT, config.STORE_ID, manifests)
    with db.connect() as conn:
        library.record(conn, entries)


def history_loop(key):
    indexed = reported = False
    while True:
        if not indexed:
            try:
                index_library()
                indexed = True
            except Exception:  # noqa: BLE001 - an absent drive must never stop a paper run
                if not reported:
                    reported = True
                    with db.connect() as conn:
                        db.audit(conn, "library.unavailable", "Library not indexed. Retrying.")
        with db.connect() as conn:
            job = conn.execute("""UPDATE jobs SET status='running' WHERE id=(
                SELECT id FROM jobs WHERE status='queued' ORDER BY created_at LIMIT 1 FOR UPDATE
            ) RETURNING id,request""").fetchone()
        if job is None:
            time.sleep(2)
            continue
        request = job["request"]
        result, error = None, None
        try:
            with operation("massive.download"):
                for field in ("start", "end"):
                    request[field] = date.fromisoformat(request[field])
                result = history.download(
                    config.ROOT, config.STORE_ID, key, **request, progress=reporter(job["id"])
                )
                index_library(
                    (result["symbol"], result["timespan"], result["adjusted"]), result["manifest"]
                )
        except history.HistoryError as exc:
            error = str(exc)
        except Exception:  # noqa: BLE001 - redact all provider failures at the worker boundary
            error = "Acquisition failed. Verify provider and storage health."
        with db.connect() as conn:
            status = "failed" if error else "completed"
            conn.execute(
                "UPDATE jobs SET status=%s,result=%s,error=%s WHERE id=%s",
                (status, Jsonb(result) if result else None, error, job["id"]),
            )
            db.audit(
                conn,
                "history." + status,
                f"{request['symbol']} · {error or str(result['rows']) + ' bars'}",
            )
