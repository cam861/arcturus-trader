# Arcturus Trader · IB Gateway connection

**Draft v0.2 · Owner Cam Schmidt**

The operator starts Docker Compose, signs in to IBKR and selects **Connect** once. Arcturus verifies the paper account and keeps it in sync through routine outages. Connecting or reconnecting never starts trading.

## One connection path

Use **IB Gateway and the TWS socket API** for all IBKR access. Start with read-only paper observation. Any future live observation must use the same code in an isolated, read-only deployment. Live orders are out of scope.

Delete the Client Portal Gateway deployment, Web API clients, certificate setup and Web API-specific tests. Update the [operator guide](ibkr.md) and related runbooks. There is no transport selector or fallback. Unreleased development data can be discarded. Start clean without importing old snapshots, recordings or approvals. Before discarding local state, verify directly in IBKR that no strategy orders or positions remain.

## Run it

- Add an `ib-gateway` service to Compose. Pin a reviewed version of the [Gateway container](https://github.com/gnzsnz/ib-gateway-docker) and a compatible Python API client. Only the worker shares the Gateway network. Use `ib-gateway:4004` for paper with this image. It forwards to Gateway’s internal port `4002`. Publish no broker port.
- Use a dedicated paper login and enable **Read-Only API**. Keep login secrets confined to Gateway at runtime, separate from the worker’s account allowlist. Provide a private Gateway window for login and MFA via loopback or an SSH tunnel. Never take over another session.
- Keep the host awake and schedule Gateway’s daily restart outside trading hours. Expect [periodic reauthentication](https://www.interactivebrokers.com/docs/third-party-integrations/tws-settings/daily-weekly-reauthentication). The console and offline tests must work with Gateway signed out.

## What Connect does

1. One worker owns the connection and uses a stable, nonzero client ID. On every connection, wait for the API handshake and verify the exact configured paper account before displaying financial data. Reject a wrong, live or ambiguous account.
2. Reconcile balances, positions, open orders and executions. Show **Observing**, the masked account and the last successful sync time only after a complete response. Missing data stays unknown. Show quote and USD/AUD availability separately.
3. On socket loss, missed heartbeat or [IBKR upstream interruption](https://www.interactivebrokers.com/docs/tws-api/doc/error/codes), mark data stale, block entries, clear pending approvals and show **Reconnecting**. Retry with backoff capped at 30 seconds, even when idle. Ignore callbacks from old sessions. On recovery, recheck the account, reconcile and restore only lost subscriptions. Resume observation and supervision of verified exposure. Never replay an uncertain order.
4. If login or MFA is required, alert the operator and wait for sign-in without repeating login attempts. On account mismatch, stop and require a new **Connect** after correction. **Disconnect** stops retries when safe under the [existing controls](Arcturus-Trader-PRD.md#3-operator-experience). Closing the browser leaves the worker running.

## How to verify

Run offline tests in cloud dev for failed handshakes, wrong accounts, incomplete snapshots, stale callbacks and upstream resets with subscriptions lost or retained. Verify that observation cannot send orders.

Run this read-only check in cloud dev if it can pull the image, reach IBKR and provide private login access. Otherwise use the same Compose stack on local Docker Desktop.

1. Sign in to paper, connect and compare the masked account, balances, positions, orders and executions with IBKR.
2. Restart Gateway while idle. Confirm the console marks data stale and returns to **Observing** within 60 seconds of Gateway accepting authenticated API connections, without another click or duplicate subscriptions.
3. Sign out and verify the login prompt. Sign back in, verify fresh data, then disconnect and confirm retries stop. No orders should be sent.

The connection is complete when these checks pass. The [20-session feed review](feed.md) and [supervised paper checks](paper.md) still apply before enabling paper orders. Missing or stale quotes or FX block entries. After any broker interruption, new entries require a fresh **Start paper**.
