"""Optional paper analyst. It can select a bounded opinion, never a broker action."""

import json
import os
import re
from datetime import UTC, datetime
from decimal import Decimal as D
from uuid import uuid4

import httpx
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, ValidationError

from . import config, db
from .telemetry import operation

SCHEMA = """
CREATE TABLE IF NOT EXISTS model_attempts (
 id uuid PRIMARY KEY, decision uuid UNIQUE NOT NULL, portfolio text NOT NULL,
 at timestamptz NOT NULL DEFAULT now(), settled_at timestamptz, model text NOT NULL,
 purpose text NOT NULL, request_id text, rate_card jsonb NOT NULL, fx numeric NOT NULL,
 maximum numeric NOT NULL, cost_usd numeric, tokens int, usage jsonb, status text NOT NULL
);
CREATE INDEX IF NOT EXISTS model_time ON model_attempts(at);
"""
PROMPT = "orb-review-1"
OUTPUT_LIMIT = 512
MODEL = os.getenv("AI_MODEL", "")
ENABLED = not config.LIVE and os.getenv("AI_ENABLED") == "enabled"
DAILY = D(os.getenv("AI_DAILY_USD", "0"))
MONTHLY = D(os.getenv("AI_MONTHLY_USD", "0"))
RATES = {k: os.getenv("AI_" + k.upper() + "_PER_M", "0") for k in ("input", "cached", "output")}
RATES["version"] = os.getenv("AI_RATE_VERSION", "")
SYSTEM = """Review a proposed US equity long trade using only the supplied numeric evidence.
Respond with ACCEPT or PASS. Use only supplied evidence keys. Return the unchanged candidate ID and expiry.
Give one short public rationale and invalidation condition. For book D choose a standard or tighter profit
target according to book capacity and candidate rank. Use standard for C. Never suggest other actions."""


class Opinion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    candidate_id: str
    verdict: str
    evidence_ids: list[str]
    reason_code: str
    rationale: str
    invalidation: str
    expires_at: str
    target: str


def validate(text, candidate, evidence, portfolio):
    opinion = Opinion.model_validate_json(text)
    if (
        opinion.candidate_id != candidate["id"]
        or opinion.expires_at != candidate["expires_at"]
        or opinion.verdict not in ("ACCEPT", "PASS")
        or not opinion.evidence_ids
        or not set(opinion.evidence_ids) <= set(evidence)
        or opinion.reason_code
        not in ("momentum", "volume", "liquidity", "risk", "context", "insufficient")
        or any(
            not val.strip() or len(val) > 280 for val in (opinion.rationale, opinion.invalidation)
        )
        or opinion.target not in (("standard", "tight") if portfolio == "D" else ("standard",))
        or datetime.fromisoformat(opinion.expires_at) <= datetime.now(UTC)
    ):
        raise ValueError("Invalid or expired analyst response")
    return opinion.model_dump()


def charge(usage, rates):
    prompt, output = usage["prompt_tokens"], usage["completion_tokens"]
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
    if any(type(n) is not int or n < 0 for n in (prompt, output, cached)) or cached > prompt:
        raise ValueError("Invalid token counts")
    return (
        (prompt - cached) * D(rates["input"])
        + cached * D(rates["cached"])
        + output * D(rates["output"])
    ) / D(1000000)


def usage(conn):
    # Unknown attempts keep their full reservation inside the applicable UTC windows.
    row = conn.execute("""SELECT
        coalesce(sum(coalesce(cost_usd,maximum)) FILTER (WHERE at>=current_date),0) AS today,
        coalesce(sum(coalesce(cost_usd,maximum)),0) AS month, count(*) AS attempts,
        count(*) FILTER (WHERE cost_usd IS NULL) AS pending
        FROM model_attempts WHERE at>=date_trunc('month',now())""").fetchone()
    configured = (
        ENABLED
        and bool(re.fullmatch(r"[a-zA-Z0-9.\-]+-\d{4}-\d\d-\d\d", MODEL))
        and os.getenv("AI_DATA_RIGHTS") == "confirmed"
        and bool(RATES["version"])
        and all(D(RATES[k]).is_finite() and D(RATES[k]) > 0 for k in ("input", "cached", "output"))
        and DAILY > 0
        and MONTHLY > 0
        and DAILY.is_finite()
        and MONTHLY.is_finite()
        and conn.execute("SELECT analyst_key FROM control").fetchone()["analyst_key"]
    )
    return {
        **row,
        "today": str(row["today"]),
        "month": str(row["month"]),
        "daily_limit": str(DAILY),
        "monthly_limit": str(MONTHLY),
        "enabled": ENABLED,
        "model": MODEL or None,
        "currency": "USD",
        "configured": configured,
    }


def available(summary, additional=D(0)):
    return summary["configured"] and all(
        D(summary[k]) < limit and D(summary[k]) + additional <= limit
        for k, limit in (("today", DAILY), ("month", MONTHLY))
    )


def reserve(candidate, portfolio, request):
    # UTF-8 bytes bound text token count. Include schema, message framing and output ceiling.
    maximum = (
        (len(json.dumps(request).encode()) + 1024) * max(D(RATES["input"]), D(RATES["cached"]))
        + OUTPUT_LIMIT * D(RATES["output"])
    ) / D(1000000)
    with db.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(8110)")
        summary = usage(conn)
        if not available(summary, maximum):
            return None
        attempt = uuid4()
        inserted = conn.execute(
            """INSERT INTO model_attempts(id,decision,portfolio,model,purpose,
              rate_card,fx,maximum,status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'pending')
              ON CONFLICT(decision) DO NOTHING""",
            (
                attempt,
                candidate["id"],
                portfolio,
                MODEL,
                PROMPT,
                Jsonb(RATES),
                candidate["fx"],
                maximum,
            ),
        )
        if not inserted.rowcount:
            return None
        for period, cap in (("today", DAILY), ("month", MONTHLY)):
            spent = D(summary[period])
            if spent < cap * D("0.8") <= spent + maximum:
                db.audit(
                    conn, "spend.warning", f"AI reservations reached 80% of the {period} limit."
                )
        return attempt


def review(candidate, portfolio, evidence):
    if not ENABLED:
        return None, "AI disabled", None
    schema = Opinion.model_json_schema()
    for field, choices in {
        "verdict": ["ACCEPT", "PASS"],
        "target": ["standard", "tight"] if portfolio == "D" else ["standard"],
        "reason_code": ["momentum", "volume", "liquidity", "risk", "context", "insufficient"],
    }.items():
        schema["properties"][field]["enum"] = choices
    payload = {
        "model": MODEL,
        "max_completion_tokens": OUTPUT_LIMIT,
        "store": False,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "candidate_id": candidate["id"],
                        "expires_at": candidate["expires_at"],
                        "book": portfolio,
                        "evidence": evidence,
                    }
                ),
            },
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "opinion", "strict": True, "schema": schema},
        },
    }
    attempt = reserve(candidate, portfolio, payload)
    if not attempt:
        return None, "AI configuration, spend limit or duplicate attempt", None
    status, answer, cost, tokens, request_id, units = "unresolved", None, None, None, None, None
    try:
        with operation("analyst.review"):
            response = httpx.post(
                "https://api.openai.com/v1/chat/completions",
                json=payload,
                headers={
                    "Authorization": "Bearer " + config.secret("openai_key"),
                    "X-Client-Request-Id": str(attempt),
                },
                timeout=7,
            )
            request_id = response.headers.get("x-request-id")
            response.raise_for_status()
            body = response.json()
            units = body["usage"]
            cost = charge(units, RATES)
            tokens = units["prompt_tokens"] + units["completion_tokens"]
            if body["model"] != MODEL or body["choices"][0]["finish_reason"] != "stop":
                raise ValueError("Model mismatch or incomplete")
            answer = validate(
                body["choices"][0]["message"]["content"], candidate, evidence, portfolio
            )
            status = "settled"
    except (
        httpx.HTTPError,
        KeyError,
        TypeError,
        ValueError,
        ValidationError,
        IndexError,
        AttributeError,
    ):
        status = "invalid" if cost is not None else "unresolved"
    with db.connect() as conn:
        conn.execute(
            """UPDATE model_attempts SET status=%s,request_id=%s,usage=%s,tokens=%s,
          cost_usd=%s,settled_at=now() WHERE id=%s AND status='pending'""",
            (status, request_id, Jsonb(units), tokens, cost, attempt),
        )
        if status != "settled":
            db.audit(conn, "analyst." + status, "No AI entry. Check response validity and usage.")
    return answer, ("Analyst " + status), str(cost) if cost is not None else None
