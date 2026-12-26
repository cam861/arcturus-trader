"""Independent broker and disk loops. Neither holds a transaction during provider I/O."""

import time
from datetime import date
from threading import Thread

from psycopg.types.json import Jsonb

from . import broker, config, db, history
from .telemetry import operation


def observe(account, epoch):
    try:
        with operation("ibkr.observe"):
            result = broker.observe(config.GATEWAY, account, config.PROFILE, config.PIN)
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
        if error:
            conn.execute(
                "UPDATE control SET broker_status='error', broker_error=%s, broker=NULL", (error,)
            )
            db.audit(conn, "broker.error", error)
        else:
            conn.execute("INSERT INTO observations(snapshot) VALUES(%s)", (Jsonb(result),))
            conn.execute(
                "UPDATE control SET broker_status='connected', broker_error=NULL, broker=%s",
                (Jsonb(result),),
            )
            if state["broker_status"] != "connected":
                db.audit(
                    conn, "broker.connected", "Allowlisted IBKR account verified and reconciled."
                )


def broker_loop():
    account = config.secret("ibkr_account")
    key = config.secret("massive_key")
    masked = "••••" + account[-4:] if len(account) >= 7 else None
    with db.connect() as guard:
        if not guard.execute("SELECT pg_try_advisory_lock(8101) AS owned").fetchone()["owned"]:
            raise RuntimeError("An observation worker is already running")
        guard.execute(
            """UPDATE control SET account=%s, broker_status='disconnected',
            broker=NULL, broker_error=NULL, epoch=epoch+1, version=version+1,
            massive_configured=%s, store=NULL, heartbeat=now()""",
            (masked, bool(key)),
        )
        guard.execute("UPDATE jobs SET status='queued' WHERE status='running'")
        db.audit(guard, "worker.ready", "Observation only. Entries inhibited. Connect explicitly.")
        guard.commit()
        thread = Thread(target=history_loop, args=(key,), daemon=True)
        thread.start()
        next_read = 0.0
        while thread.is_alive():
            state = guard.execute("""UPDATE control SET heartbeat=now()
                                     RETURNING broker_status,epoch""").fetchone()
            guard.commit()
            if (
                state["broker_status"] in ("connecting", "connected")
                and time.monotonic() >= next_read
            ):
                observe(account, state["epoch"])
                next_read = time.monotonic() + 20
            time.sleep(2)
        raise RuntimeError("Download worker stopped")


def history_loop(key):
    refresh_at = 0.0
    while True:
        if time.monotonic() >= refresh_at:
            store = history.status(config.ROOT, config.STORE_ID)
            with db.connect() as conn:
                conn.execute("UPDATE control SET store=%s", (Jsonb(store),))
            refresh_at = time.monotonic() + 30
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
                result = history.download(config.ROOT, config.STORE_ID, key, **request)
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
        refresh_at = 0
