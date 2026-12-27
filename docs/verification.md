# Observation UAT evidence

Tested in the Linux cloud workspace with Python 3.12, Node 24, Docker 29, Compose 2.40, PostgreSQL 17 and Chromium. The paper acceptance run used the configured 1Password vault, the official OP CLI and the application's own Massive REST client. The test database and registered market data volume were temporary memory-backed mounts. The cloud CA was supplied to the build and relevant containers for outbound TLS. No customer credentials, licensed market records or recorded provider responses are included in Git.

## Paper bootstrap and historical acquisition

The OP CLI verified the existing `IBKR/ibkr_account` and `Massive/massive_key` fields. The account passed the paper format check. Provisioning retained the existing items. Compose bootstrap exited successfully, the worker reported an account and a provider key, and owner sign-in succeeded. This verifies credential loading. Only an authenticated IBKR session can verify account ownership and brokerage access.

The following adjusted SPY requests ran through the authenticated FastAPI interface, PostgreSQL queue, worker, Massive API, partitioned Parquet store and CSV endpoint. All dates are inclusive. There were no missing sessions in these requests.

| Dates in May 2026 | Bars | Sessions downloaded | Sessions reused | Exported data rows |
|---|---|---:|---:|---:|
| 4–5 | Daily | 2 | 0 | 2 |
| 4–5, repeated | Daily | 0 | 2 | 2 |
| 4–5 | Regular session minute | 2 | 0 | 780 |
| 4–5, repeated | Regular session minute | 0 | 2 | 780 |
| 4–6 | Daily | 1 | 2 | 3 |

Each repeated request returned the same pinned manifest and byte-identical CSV. The service verified the referenced Parquet checksums before export. All five jobs completed. The test stack was stopped after verification.

## Broker status

The official Client Portal Gateway ran in an isolated network shared with the worker. The adapter verified the TLS leaf against the gateway keystore on loopback. The gateway logged a refused upstream connection to `api.ibkr.com:443` during the authentication-status request. The adapter reported a timeout. A separate HTTP check through the environment proxy reached IBKR and received HTTP 401 while signed out. No authenticated broker session, balances, positions or orders were observed. The unavailable-gateway test left no broker snapshot. No orders were sent.

## Other completed checks

- Checked both Compose configurations. Built the application and bootstrap images and verified OpenTelemetry log, span and metric delivery.
- Validated anonymous and cross-origin rejection, CSRF checks, session revocation, profile isolation, stale commands, duplicate Stop requests and absence of an order route. An isolated live-profile test with temporary credentials and a temporary TLS certificate required a valid TOTP, set a Secure cookie and refused a reused code.
- Checked Overview, Accounts, Orders & positions, Market data and Journal at 390 and 1440 pixels in both themes. Tested sign-in, Stop, sign-out and theme persistence against the running server in disconnected and unconfigured states.
- Restarted the worker. The journal retained previous entries, the command version advanced and the broker remained disconnected.
- Ruff, TypeScript checks and the production build passed. The latest Python run passed 19 tests and skipped the atomic publication test because workspace free space was below 20 GB. That test passed earlier with more space. The real download workflow also exercised atomic publication on the registered temporary volume.

## Operator acceptance remaining

1. Complete [IBKR paper acceptance](ibkr.md) on the computer running Client Portal Gateway. Verify the certificate, interactive login and MFA, exact returned account, balances, positions, executions, disconnect and reauthentication. Use a separate vault and profile for any future production observation test.
2. Verify [storage registration and recovery](history.md) on the intended external volume, including free space, volume identity, permissions and persistence across restart. Confirm ongoing data retention rights.
3. Keep execution disabled. This milestone does not qualify a feed, validate a strategy or authorise trading.
