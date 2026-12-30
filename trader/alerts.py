"""Operator-configured incident delivery. Send only bounded event identifiers."""

import os
import time
from urllib.parse import urlsplit

import httpx

from . import config, db

SCHEMA = """
CREATE TABLE IF NOT EXISTS notifications(
  event bigint PRIMARY KEY REFERENCES events, delivered timestamptz, attempts int DEFAULT 0,
  last_attempt timestamptz
);
"""
ACTIONS = (
    "broker.error",
    "paper.incident",
    "paper.overdue",
    "paper.inhibited",
    "storage.unavailable",
    "engine.error",
    "analyst.unresolved",
    "feed.interruption",
    "scanner.unavailable",
    "scanner.degraded",
    "scanner.ready",
    "spend.warning",
)


def run():
    url = (
        config.secret("alert_webhook")
        if not config.LIVE and os.getenv("ALERTS_ENABLED") == "enabled"
        else ""
    )
    if not url or urlsplit(url).scheme != "https":
        return
    while True:
        time.sleep(5)
        with db.connect() as conn:
            event = conn.execute(
                """SELECT e.id,e.at,e.action FROM events e LEFT JOIN notifications n
               ON n.event=e.id WHERE e.action=ANY(%s) AND e.at>now()-interval '1 day'
               AND n.delivered IS NULL AND (n.attempts IS NULL OR (n.attempts<3 AND
               n.last_attempt < now()-interval '60 seconds')) AND NOT EXISTS(
                 SELECT 1 FROM events prev WHERE prev.action=e.action AND prev.id<e.id
                 AND prev.at>e.at-interval '5 minutes')
               ORDER BY e.id LIMIT 1""",
                (list(ACTIONS),),
            ).fetchone()
            if event is None:
                continue
            conn.execute(
                """INSERT INTO notifications VALUES(%s,NULL,1,now()) ON CONFLICT(event)
                DO UPDATE SET attempts=notifications.attempts+1,last_attempt=now()""",
                (event["id"],),
            )
        try:
            httpx.post(
                url,
                json={
                    "id": event["id"],
                    "environment": config.PROFILE,
                    "action": event["action"],
                    "at": event["at"].isoformat(),
                },
                timeout=4,
            ).raise_for_status()
        except httpx.HTTPError:
            with db.connect() as conn:
                db.audit(
                    conn,
                    "alert.failed",
                    "Incident delivery failed. Check the paper alert receiver.",
                )
        else:
            with db.connect() as conn:
                conn.execute(
                    "UPDATE notifications SET delivered=now() WHERE event=%s", (event["id"],)
                )
