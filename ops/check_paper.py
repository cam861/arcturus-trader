"""Verify a running local paper console without a broker, data or stored test identities."""

import getpass
from uuid import uuid4

import httpx


def verify(client: httpx.Client, password: str):
    def expect(response, status):
        if response.status_code != status:
            raise RuntimeError(
                f"{response.request.url.path} returned {response.status_code}, expected {status}"
            )
        if status != 204:
            return response.json()

    public = expect(client.get("/api/state"), 401)
    if public["profile"] != "paper":
        raise RuntimeError("Use an isolated paper deployment for this check.")
    expect(client.get("/api/feed/report"), 401)
    expect(client.get("/api/reports"), 401)
    state = expect(client.post("/api/login", json={"password": password}), 200)
    if not state["worker_online"]:
        raise RuntimeError("Worker is offline.")
    if state["run"]["enabled"] or state["run"]["running"] or state["run"]["intents"]:
        raise RuntimeError("Use an isolated observation deployment with no paper exposure.")
    expect(client.get("/api/feed/report"), 200)
    report = expect(client.get("/api/reports"), 200)
    if [r["portfolio"] for r in report["books"]] != list("ABCD"):
        raise RuntimeError("Expected four isolated research books.")
    for kind in (
        "books",
        "daily",
        "usage",
        "decisions",
        "executions",
        "comparison",
        "reconciliation",
        "outcomes",
        "trades",
    ):
        response = client.get(f"/api/reports/{kind}.csv")
        if response.status_code != 200 or not response.content.startswith(
            b"version,profile,account,"
        ):
            raise RuntimeError(f"Missing export for {kind}.")
    body = {"version": state["version"], "profile": "paper"}
    headers = {"X-CSRF-Token": state["csrf"], "Idempotency-Key": str(uuid4())}
    expect(client.post("/api/stop", json=body), 403)
    expect(client.post("/api/stop", json={**body, "profile": "live"}, headers=headers), 409)
    expect(client.post("/api/orders", json=body, headers=headers), 404)
    for _ in range(2):
        updated = expect(client.post("/api/stop", json=body, headers=headers), 200)
        if updated["version"] != state["version"] + 1:
            raise RuntimeError("Unexpected command version. Check the journal.")
    headers["Idempotency-Key"] = str(uuid4())
    expect(client.post("/api/reconcile", json=body, headers=headers), 409)
    expect(client.post("/api/stop", json=body, headers=headers), 200)
    headers["Idempotency-Key"] = str(uuid4())
    expect(client.post("/api/logout", json=body, headers=headers), 204)
    expect(client.get("/api/state"), 401)
    print(
        "Paper worker, session, CSRF, profile, idempotency, stale command and logout checks passed."
    )


if __name__ == "__main__":
    with httpx.Client(base_url="http://127.0.0.1:8080", timeout=10) as client:
        verify(client, getpass.getpass("Paper console password: "))
