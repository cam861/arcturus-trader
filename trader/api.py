"""Same-origin operator console with explicit, profile-bound paper controls."""

import hmac
import secrets
import time
from datetime import date, timedelta
from uuid import UUID

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import (
    config,
    db,
    engine,
    feed,
    history,
    library,
    paper,
    replay,
    reports,
    strategy,
    watchlist,
)
from .reader import WebReader
from .telemetry import operation

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
COOKIE = "__Host-arcturus-live" if config.LIVE else "arcturus-paper"
DURATION = 4 * 3600


def fail(code, detail, **extra):
    return JSONResponse(
        {"detail": detail, "profile": config.PROFILE, **extra},
        status_code=code,
        headers={"Cache-Control": "no-store"},
    )


@app.exception_handler(RequestValidationError)
async def invalid(_, __):
    # Never echo a password, OTP, or submitted body.
    return fail(422, "Invalid request fields.")


@app.exception_handler(HTTPException)
async def rejected(_, exc):
    return fail(exc.status_code, exc.detail)


@app.middleware("http")
async def secure(request: Request, call_next):
    if config.LIVE and request.url.scheme != "https":
        return fail(403, "HTTPS required.")
    if (
        request.url.path.startswith("/api/")
        and request.url.path != "/api/login"
        and not request.cookies.get(COOKIE)
    ):
        return fail(401, "Please sign in.")
    if request.method == "POST":
        origin = request.headers.get("origin")
        if origin and origin != str(request.base_url).rstrip("/"):
            return fail(403, "Origin rejected.")
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return fail(415, "Expected JSON.")
        size = request.headers.get("content-length", "")
        if not size.isdigit() or len(size) > 5 or int(size) > 8192:
            return fail(413, "Invalid request size.")
    response = await call_next(request)
    response.headers.update(
        {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        }
    )
    return response


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=1, max_length=512)
    otp: str = Field(default="", max_length=6)


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(strict=True, ge=0)
    profile: str


class Start(Command):
    mapping: str = Field(max_length=128)


class Watch(Command):
    symbol: str = Field(pattern=f"^{watchlist.SYMBOL}$")
    archive: StrictBool


class Flatten(Command):
    confirmation: str = Field(min_length=1, max_length=1024)


class Acquisition(Command):
    symbol: str = Field(max_length=16)
    start: date
    end: date
    timespan: str
    adjusted: StrictBool
    rights_confirmed: StrictBool


def digest(value):
    return hmac.digest(config.secret("session_key").encode(), value.encode(), "sha256").hex()


def authorize(conn, request, mutation=False):
    token = request.cookies.get(COOKIE, "")
    session = (
        conn.execute(
            "SELECT * FROM sessions WHERE id=%s AND expires>now()", (digest(token),)
        ).fetchone()
        if token
        else None
    )
    if not session:
        raise HTTPException(401, "Please sign in.")
    if mutation and not secrets.compare_digest(
        session["csrf"], request.headers.get("x-csrf-token", "")
    ):
        raise HTTPException(403, "Refresh your session and retry.")
    return session


def snapshot(conn, session):
    current = db.control(conn)
    result = {
        k: current[k]
        for k in (
            "profile",
            "version",
            "account",
            "broker_status",
            "broker_error",
            "fx",
            "broker",
            "massive_configured",
            "worker_online",
            "store",
        )
    }
    if not result["store"]:
        result["store"] = {
            "ready": False,
            "message": "Waiting for storage check.",
            "used_bytes": None,
            "limit_bytes": 500_000_000_000,
            "routine_limit_bytes": 450_000_000_000,
        }
    result.update(engine.state(conn, current))
    result["csrf"] = session["csrf"]
    result["events"] = conn.execute(
        "SELECT at,action,detail FROM events ORDER BY id DESC LIMIT 100"
    ).fetchall()
    result["jobs"] = []
    for row in conn.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT 100"):
        params = row.pop("request")
        result["jobs"].append({**row, **params})
    result["library"] = library.listing(conn)
    result["watchlist"] = watchlist.listing(conn)
    return result


@app.get("/api/state")
def state(request: Request):
    with db.connect() as conn:
        return snapshot(conn, authorize(conn, request))


@app.post("/api/login")
def login(body: Login, response: Response):
    with operation("owner.login"), db.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(8102)")
        failures = conn.execute("""SELECT count(*) AS n FROM events
            WHERE action='login.failed' AND at>now()-interval '5 minutes'""").fetchone()["n"]
        if failures >= 5:
            return fail(429, "Too many attempts. Retry in five minutes.")
        try:
            valid = PasswordHasher().verify(config.secret("owner_hash"), body.password)
        except (VerificationError, ValueError):
            valid = False
        if valid and config.LIVE:
            instant = int(time.time())
            step = instant // 30
            valid = (
                body.otp.isascii()
                and body.otp.isdigit()
                and pyotp.TOTP(config.secret("totp_secret")).verify(body.otp, for_time=instant)
                and conn.execute(
                    "UPDATE control SET otp_counter=%s WHERE otp_counter<%s", (step, step)
                ).rowcount
                == 1
            )
        if not valid:
            db.audit(conn, "login.failed", "Owner credentials rejected.")
            return fail(401, "Sign-in failed. Check your credentials.")
        token = secrets.token_urlsafe(32)
        conn.execute("DELETE FROM sessions WHERE expires<=now()")
        session = conn.execute(
            """INSERT INTO sessions(id,csrf,expires)
            VALUES(%s,%s,now()+%s*interval '1 second') RETURNING *""",
            (digest(token), secrets.token_urlsafe(32), DURATION),
        ).fetchone()
        response.set_cookie(
            COOKIE, token, httponly=True, secure=config.LIVE, samesite="strict", max_age=DURATION
        )
        db.audit(conn, "login", "Owner signed in.")
        return snapshot(conn, session)


def enqueue(conn, current, key, body):
    if not body.rights_confirmed:
        raise HTTPException(422, "Confirm market data rights first.")
    params = body.model_dump(exclude={"version", "profile", "rights_confirmed"})
    params["symbol"] = params["symbol"].strip().upper()
    try:
        history.validate_request(**params)
    except history.HistoryError as exc:
        raise HTTPException(422, str(exc)) from None
    if not current["massive_configured"]:
        raise HTTPException(409, "Set massive_key in 1Password and restart.")
    if not (current["store"] or {}).get("ready"):
        raise HTTPException(409, "Verify the shared data store and capacity.")
    for field in ("start", "end"):
        params[field] = params[field].isoformat()
    queued = conn.execute(
        "INSERT INTO jobs(id,request) VALUES (%s,%s) ON CONFLICT DO NOTHING", (key, Jsonb(params))
    ).rowcount
    return (
        f"{params['symbol']} {params['timespan']} bars queued."
        if queued
        else "Request already active."
    )


def command(request, action, body):
    with operation("command." + action), db.connect() as conn:
        current = db.control(conn, lock=True)
        session = authorize(conn, request, mutation=True)
        if body.profile != current["profile"]:
            raise HTTPException(409, "Profile mismatch.")
        try:
            key = UUID(request.headers.get("idempotency-key", ""))
        except ValueError:
            raise HTTPException(400, "A unique command UUID is required.") from None
        data = body.model_dump(mode="json")
        previous = conn.execute("SELECT * FROM commands WHERE id=%s", (key,)).fetchone()
        if previous:
            if (previous["session_id"], previous["action"], previous["body"]) != (
                session["id"],
                action,
                data,
            ):
                raise HTTPException(409, "Command UUID has already been used.")
            return snapshot(conn, session)
        if action not in ("stop", "logout") and body.version != current["version"]:
            return fail(
                409,
                "State changed. Refresh and retry.",
                state=jsonable_encoder(snapshot(conn, session)),
            )
        if action in ("connect", "reconcile", "history") and not current["worker_online"]:
            raise HTTPException(503, "Worker unavailable. Inspect IBKR directly.")
        conn.execute(
            "INSERT INTO commands(id,session_id,action,body) VALUES(%s,%s,%s,%s)",
            (key, session["id"], action, Jsonb(data)),
        )
        if action == "logout":
            conn.execute("DELETE FROM sessions WHERE id=%s", (session["id"],))
            db.audit(conn, action, "Owner session revoked.")
            response = Response(status_code=204)
            response.delete_cookie(COOKIE, secure=config.LIVE, httponly=True, samesite="strict")
            return response
        if action == "history":
            detail = enqueue(conn, current, key, body)
        elif action == "watchlist":
            try:
                detail = watchlist.edit(conn, body.symbol, body.archive)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
        elif action == "start":
            paper.start(conn, current, body.mapping)
            detail = "Paper start accepted. Only portfolio C can reserve broker entries."
        elif action == "flatten":
            paper.flatten(conn, current, body.confirmation)
            detail = "Flatten requested. Verify remaining exposure at IBKR."
        elif action == "stop":
            paper.stop(conn, "Owner inhibited new entries.")
            detail = "Entries inhibited. Working strategy entries require reconciliation."

        else:
            disconnect = action == "disconnect"
            if current["broker_status"] == "error":
                if action == "reconcile":
                    raise HTTPException(409, "Correct the account and select Connect.")
                if action == "connect":
                    conn.execute(
                        """UPDATE control SET broker_status='connecting', epoch=epoch+1,
                        broker_error=NULL, version=version+1"""
                    )
                    db.audit(conn, action, "Rechecking account identity.")
                    return snapshot(conn, session)
            if not paper.can_disconnect(conn) or (
                action == "reconcile" and current["broker_status"] == "connected"
            ):
                if action != "reconcile":
                    raise HTTPException(
                        409, "Stop and resolve strategy exposure before disconnecting or switching."
                    )
                # Keep the verified snapshot, session epoch and protective supervision intact.
                conn.execute("UPDATE control SET refresh_requested=true,version=version+1")
                db.audit(conn, action, "Requested account reconciliation.")
                return snapshot(conn, session)

            if not disconnect and not current["account"]:
                raise HTTPException(409, "Set ibkr_account in 1Password and restart.")
            if action == "reconcile" and current["broker_status"] == "disconnected":
                raise HTTPException(409, "Connect before reconciling.")
            conn.execute(
                """UPDATE control SET epoch=epoch+1, broker_status=%s,
                broker=NULL, fx=NULL, broker_error=NULL""",
                ("disconnected" if disconnect else "connecting",),
            )
            detail = (
                "Observation disconnected." if disconnect else "Requested account verification."
            )
        db.audit(conn, action, detail)
        conn.execute("UPDATE control SET version=version+1")
        return snapshot(conn, session)


@app.exception_handler(paper.PaperError)
async def paper_rejected(_, exc):
    return fail(409, str(exc))


@app.post("/api/start")
def start_paper(request: Request, body: Start):
    return command(request, "start", body)


@app.post("/api/flatten")
def flatten_paper(request: Request, body: Flatten):
    return command(request, "flatten", body)


@app.get("/api/feed/report")
def feed_report(request: Request):
    with db.connect() as conn:
        authorize(conn, request)
        return JSONResponse(
            jsonable_encoder(feed.report(conn)),
            headers={"Content-Disposition": 'attachment; filename="arcturus-feed.json"'},
        )


@app.get("/api/chart/{symbol}")
def chart(request: Request, symbol: str, session: date | None = None):
    with db.connect() as conn:
        authorize(conn, request)
        day = session or strategy.session()
        contract = conn.execute(
            "SELECT conid FROM watchlist WHERE symbol=%s AND conid IS NOT NULL", (symbol,)
        ).fetchone()
        if not contract:
            raise HTTPException(404, "Unknown watchlist symbol.")
        rows = feed.chart_bars(conn, symbol, contract["conid"], day)
        return {
            "symbol": symbol,
            "session": day,
            "bars": [
                {
                    k: str(r[k]) if k not in ("at", "complete") and r[k] is not None else r[k]
                    for k in ("at", "open", "high", "low", "close", "volume", "vwap", "complete")
                }
                for r in rows
            ],
        }


@app.get("/api/decisions/{key}")
def decision(request: Request, key: UUID):
    with db.connect() as conn:
        authorize(conn, request)
        item = conn.execute("SELECT * FROM decisions WHERE id=%s", (key,)).fetchone()
        if not item:
            raise HTTPException(404, "Unknown decision.")
        for event in conn.execute(
            "SELECT at,kind,detail FROM paper_events WHERE intent=%s ORDER BY id", (key,)
        ):
            item["nodes"].append(
                {
                    "id": str(len(item["nodes"]) + 1),
                    "parent": item["nodes"][-1]["id"],
                    "label": "Paper " + event["kind"],
                    "reason": event["at"].isoformat(),
                    "status": "observed",
                    "evidence": event["detail"],
                }
            )
        return item


def generate(request, start, end):
    end = end or strategy.session()
    start = start or end - timedelta(days=89)
    if not 0 <= (end - start).days <= 366:
        raise HTTPException(422, "Choose an ordered reporting window of up to 367 calendar days.")
    with operation("reports.build"), db.connect() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        authorize(conn, request)
        return reports.build(conn, start, end)


@app.get("/api/reports")
def report(request: Request, start: date | None = None, end: date | None = None):
    return generate(request, start, end)


@app.get("/api/reports/{kind}.csv")
def export_report(request: Request, kind: str, start: date | None = None, end: date | None = None):
    if kind not in reports.KINDS:
        raise HTTPException(404, "Unknown report.")
    data = generate(request, start, end)
    return Response(
        reports.export(data, kind),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="arcturus-{kind}-{data["end"]}.csv"'
        },
    )


@app.post("/api/history")
def acquire(request: Request, body: Acquisition):
    return command(request, "history", body)


@app.post("/api/watchlist")
def watch(request: Request, body: Watch):
    return command(request, "watchlist", body)


@app.post("/api/{action}")
def handle(request: Request, action: str, body: Command):
    if action not in ("logout", "connect", "reconcile", "disconnect", "stop"):
        raise HTTPException(404, "Unknown command.")
    return command(request, action, body)


@app.get("/api/tickers")
def find_tickers(request: Request, q: str = Query(max_length=60)):
    with db.connect() as conn:
        authorize(conn, request)
        return library.search(conn, q)


def completed(conn, job_id):
    row = conn.execute(
        "SELECT result FROM jobs WHERE id=%s AND status='completed'", (job_id,)
    ).fetchone()
    if not row:
        raise HTTPException(404, "Completed acquisition not found.")
    return row["result"]


def held(conn, symbol, timespan, adjusted):
    entry = library.find(conn, symbol, timespan, adjusted)
    if not entry:
        raise HTTPException(404, "Not in the market data library.")
    return entry


def bars_csv(manifest, name):
    try:
        lines = history.export_csv(manifest, reader=WebReader())
    except history.HistoryError as exc:
        raise HTTPException(409, str(exc)) from None
    return StreamingResponse(
        lines,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'},
    )


@app.get("/api/library/export.csv")
def export_library(request: Request, symbol: str, timespan: str, adjusted: bool):
    with db.connect() as conn:
        authorize(conn, request)
        entry = held(conn, symbol, timespan, adjusted)
    policy = "adjusted" if adjusted else "unadjusted"
    return bars_csv(
        entry["manifest"],
        f"{entry['symbol']}-{entry['timespan']}-{policy}-{entry['start']}-{entry['end']}",
    )


@app.get("/api/library/replay.csv")
def replay_library(request: Request, symbol: str):
    with db.connect() as conn:
        authorize(conn, request)
        entry = held(conn, symbol, "minute", False)
        recorded = decisions(conn, entry)
    return replay_csv(entry, recorded, f"opening-range-{entry['symbol']}")


@app.get("/api/history/{job_id}/export")
def export(request: Request, job_id: UUID):
    with db.connect() as conn:
        authorize(conn, request)
        job = completed(conn, job_id)
    return bars_csv(job["manifest"], f"massive-{job_id}")


def decisions(conn, job):
    return {
        r["session"]: r
        for r in conn.execute(
            """SELECT session,evidence->>'bar_end' AS bar_end, verdict FROM decisions
           WHERE session BETWEEN %s AND %s AND strategy=%s AND portfolio='A' AND symbol=%s""",
            (job["start"], job["end"], strategy.VERSION, job["symbol"]),
        )
    }


def replay_csv(job, recorded, name):
    try:
        with operation("history.replay"):
            data = replay.coverage(job, recorded, reader=WebReader())
    except history.HistoryError as exc:
        raise HTTPException(409, str(exc)) from None
    return Response(
        data,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'},
    )


@app.get("/api/history/{job_id}/replay.csv")
def replay_history(request: Request, job_id: UUID):
    with db.connect() as conn:
        authorize(conn, request)
        job = completed(conn, job_id)
        recorded = decisions(conn, job)
    return replay_csv(job, recorded, f"opening-range-{job_id}")


@app.get("/health")
def health():
    with db.connect() as conn:
        return {"ready": db.control(conn)["profile"] == config.PROFILE}


@app.get("/")
def index():
    return FileResponse("frontend/dist/index.html")


app.mount("/assets", StaticFiles(directory="frontend/dist/assets", check_dir=False))
