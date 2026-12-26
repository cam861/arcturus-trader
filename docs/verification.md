# Observation UAT evidence

Tested in the Linux cloud workspace with Python 3.12, Node 24, Docker 29, Compose 2.40, PostgreSQL 17 and Chromium. Builds used the workspace CA through an ephemeral BuildKit secret for package downloads. Tests used newly generated temporary login and service credentials on memory-backed volumes. No provider simulations, captured responses or sample trading records ship with the application.

## Completed locally

- Checked paper and live Compose configuration. Built the application and bootstrap images, checked the official OP CLI binary, and started PostgreSQL, the web server, worker and OpenTelemetry Collector. Verified that the Collector received logs, spans and metrics. The credential distribution step ran with temporary values because the vault was unreachable.
- Validated password sign-in, blocked anonymous requests, CSRF rejection, stale version conflicts, mandatory profile match, duplicate command handling, Stop on a stale version, session revocation and absence of an order route. An isolated live deployment with a temporary TLS certificate required a valid TOTP, set a Secure cookie and refused a reused code.
- Checked Overview, Accounts, Orders & positions, Market data and Journal at 390 and 1440 pixels, in light and dark modes. Tested sign-in, Stop, sign-out and theme persistence against the running server. These checks cover unconfigured and disconnected states.
- Restarted the worker. The journal retained previous entries, the command version advanced and the broker remained disconnected.
- Verified two actual SPY daily bars for 4–5 May 2026 and the 390 regular one-minute bars on 4 May through the connected Massive service. Checked the application's session filtering and in-memory Parquet round trip, plus CSV row count for the minute session. No market files were persisted. This path used the connector's authentication.
- Ran Ruff and the Python tests. All 15 broker and storage tests passed before the container builds consumed the workspace's spare disk. The expanded suite passed 17 checks and skipped the atomic publication check when free space fell below its 20 GB safety floor. The production Vite build and TypeScript checks passed.

## Pending on the operator host

1. Run the [OP CLI provisioning and bootstrap](../README.md#quick-start-on-the-docker-host) with the intended vault. Cloud egress policy refused access to the 1Password host, so no items were created in the vault. Verify that bootstrap exits successfully under a read-only identity.
2. Follow [IBKR acceptance](ibkr.md) for a signed-in Client Portal Gateway. A local session was unavailable in the cloud. Check the account against IBKR, disconnect and reauthenticate. Repeat on the separate production observation profile if required. No broker orders were sent.
3. Follow [Massive acceptance](history.md) with the registered physical volume. The cloud policy also refused direct access to api.massive.com. Verify the worker's own key, entitlement, publication, reuse and CSV download through the browser. Test wrong-volume rejection on the actual target host.
4. Keep execution disabled. This milestone does not qualify a feed, validate a strategy, grant data rights or establish any readiness for real trading.
