"""Request checks run against the real ASGI routes with no identity or DB required."""

import asyncio
from uuid import uuid4

import httpx

from trader.api import app


def send(method, path, **kwargs):
    async def call():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://127.0.0.1"
        ) as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(call())


def test_protected_routes_reject_missing_session_before_dispatch():
    for path in [
        "/api/state",
        "/api/feed/report",
        "/api/chart/TSLA",
        "/api/reports",
        "/api/reports/trades.csv",
        f"/api/decisions/{uuid4()}",
        "/api/tickers?q=tesla",
        "/api/library/export.csv?symbol=SPY&timespan=day&adjusted=true",
        "/api/library/replay.csv?symbol=SPY",
        f"/api/history/{uuid4()}/export",
        f"/api/history/{uuid4()}/replay.csv",
    ]:
        response = send("GET", path)
        assert response.status_code == 401
        assert response.headers["Cache-Control"] == "no-store"
        assert set(response.json()) == {"profile", "detail"}
    for command in ["connect", "reconcile", "disconnect", "stop", "history", "watchlist", "logout"]:
        assert send("POST", "/api/" + command, json={}).status_code == 401


def test_login_rejects_wrong_origin_format_and_size():
    path = "/api/login"
    assert send("POST", path, headers={"Origin": "https://example.com"}, json={}).status_code == 403
    assert send("POST", path, data={"password": ""}).status_code == 415
    assert send("POST", path, json={"password": "x" * 8193}).status_code == 413


def test_validation_never_reflects_secrets():
    value = uuid4().hex
    response = send("POST", "/api/login", json={"password": value, "extra": value})
    assert response.status_code == 422
    assert value not in response.text
