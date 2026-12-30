"""PostgreSQL owns all command and observation state for one deployment."""

import os

import psycopg
from psycopg.rows import dict_row

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS control (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    profile text NOT NULL,
    version bigint NOT NULL DEFAULT 0,
    epoch bigint NOT NULL DEFAULT 0,
    account text,
    broker_status text NOT NULL DEFAULT 'disconnected',
    broker_error text,
    broker jsonb,
    heartbeat timestamptz,
    store jsonb,
    massive_configured boolean NOT NULL DEFAULT false,
    otp_counter bigint NOT NULL DEFAULT -1
);
CREATE TABLE IF NOT EXISTS sessions (
    id text PRIMARY KEY,
    csrf text NOT NULL,
    expires timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS commands (
    id uuid PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    session_id text NOT NULL,
    action text NOT NULL,
    body jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id uuid PRIMARY KEY REFERENCES commands,
    created_at timestamptz NOT NULL DEFAULT now(),
    request jsonb NOT NULL,
    status text NOT NULL DEFAULT 'queued',
    error text,
    result jsonb
);
CREATE UNIQUE INDEX IF NOT EXISTS active_request ON jobs(request)
    WHERE status IN ('queued','running');
CREATE TABLE IF NOT EXISTS events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    action text NOT NULL, detail text NOT NULL
);
CREATE INDEX IF NOT EXISTS recent_events ON events(action,at);
CREATE TABLE IF NOT EXISTS observations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    snapshot jsonb NOT NULL
);
"""


def connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "db"),
        dbname="trader",
        user="arcturus",
        password=config.secret("db_password"),
        connect_timeout=5,
        row_factory=dict_row,
        options="-c timezone=UTC -c statement_timeout=10000",
    )


def migrate():
    from . import alerts, analyst, books, engine, feed, library, paper, recovery, watchlist

    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(8100)")
        for schema in (
            SCHEMA,
            library.SCHEMA,
            watchlist.SCHEMA,
            engine.SCHEMA,
            feed.SCHEMA,
            recovery.SCHEMA,
            analyst.SCHEMA,
            books.SCHEMA,
            paper.SCHEMA,
            alerts.SCHEMA,
        ):
            db.execute(schema)
        db.execute(
            "INSERT INTO control(profile) VALUES(%s) ON CONFLICT DO NOTHING", (config.PROFILE,)
        )
        if control(db)["profile"] != config.PROFILE:
            raise RuntimeError("Database belongs to a different profile")


def control(db, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return db.execute(
        """SELECT *, coalesce(heartbeat > now() - interval '45 seconds', false)
                       AS worker_online FROM control"""
        + suffix
    ).fetchone()


def audit(db, action, detail):
    db.execute("INSERT INTO events(action,detail) VALUES (%s,%s)", (action, detail))
