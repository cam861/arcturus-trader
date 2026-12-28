# UAT evidence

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

## IB Gateway socket checks

The TWS client was exercised against a loopback protocol simulator in an isolated Docker test image. Checks included authentication handshake timeouts, account identity, incomplete responses, disconnection, retained and lost subscriptions, stale callbacks, FX and quote freshness. Paper order tests used a mocked sender. Both paper and live Compose configurations validated. Registry access was unavailable, so the actual Gateway image, login, account values and restart timing still need the [read-only paper check](ibkr.md). No broker orders were sent.

The remaining historical results below predate the socket change.

## Other completed checks

- Checked both Compose configurations. Built the application and bootstrap images and verified OpenTelemetry log, span and metric delivery.
- Validated anonymous and cross-origin rejection, CSRF checks, session revocation, profile isolation, stale commands, duplicate Stop requests and absence of an order route. An isolated live-profile test with temporary credentials and a temporary TLS certificate required a valid TOTP, set a Secure cookie and refused a reused code.
- Checked Overview, Accounts, Orders & positions, Market data and Journal at 390 and 1440 pixels in both themes. Tested sign-in, Stop, sign-out and theme persistence against the running server in disconnected and unconfigured states.
- Restarted the worker. The journal retained previous entries, the command version advanced and the broker remained disconnected.
- Ruff, TypeScript checks and the production build passed. The initial Python run passed 19 tests and skipped the atomic publication test because workspace free space was below 20 GB. That test passed earlier with more space. The real download workflow also exercised atomic publication on the registered temporary volume.

## Scanner, paper controls and evaluation

The operator separately confirmed that the paper account was working on their host. The cloud tests did not access that signed-in session.

- Integrated the paper gateway changes from `730f746`. Used the OP CLI to provision the optional Paper AI item without replacing existing fields. Ran an isolated Compose deployment with the research overlay, a three-symbol watchlist, temporary PostgreSQL and a registered memory-backed store. Bootstrap, owner login, storage registration and worker startup succeeded.
- Downloaded 780 real, unadjusted SPY minute bars for May 4–5, 2026. The repeated request reused both sessions. The pinned range and historical signal CSV were identical. An independent in-memory check on SPY, AAPL and MSFT for May 4 processed 1,170 minute bars and 225 five-minute feature sets. Two first breakouts were detected. This check excluded live quotes and prior-session baselines.
- Exercised the authenticated chart, complete feed report, portfolio report and nine CSV endpoints. With no signed-in gateway, Start and invalid Flatten returned 409, arbitrary orders returned 404, Stop returned 200 and logout returned 204. Verified replay, CSRF, session revocation and stale version handling. PostgreSQL migration replay, session settings, report queries, independent initial capacities and an empty recording window were checked separately. A missing stream cannot be counted as a complete no-trade day.
- Checked all nine console views at 390 and 1440 pixels in both themes against the paper server. No page-level horizontal overflow or browser errors occurred. The checks covered disconnected states and completed history requests. A populated real-time decision graph and broker execution table still require provider observations.
- Ruff, TypeScript, Vite production build, paper and live Compose validation passed. The research stack was exercised on the application image. Later report and cohort changes were checked against PostgreSQL and the frontend was rebuilt. All **45 Python tests** passed in a network-isolated container with an adequately sized temporary filesystem, including atomic publication and loopback TLS checks. Both test deployments were shut down.

## Operator acceptance remaining

1. Verify the [registered drive](history.md), contract IDs, streaming permissions, volume units, clock and USD/AUD FX on the paper host. Compare the TWS tick stream and recorded bars to the gateway. Run [the frozen qualification](feed.md) for 20 full sessions, review divergences, verify drift and test disruptions. There is no measured Pass yet.
2. Approve data-use rights, a dated model, prices and spending caps before any paid call. Validate invoice attribution, timeouts and webhook delivery under supervision. No model or external alert requests were sent during development.
3. Follow [the supervised paper checklist](paper.md) only after qualification. No paper or production orders were sent. Verify broker bracket acceptance, actual fills, protection, cancellation, Flatten, loss of connectivity, recovery and statement reconciliation. Neither account connectivity nor passing local tests proves the order lifecycle.
4. Accumulate forward evidence before drawing conclusions. The reports require 60 complete sessions and 200 closed trades per strategy. Verify the load and latency objectives separately. Historical coverage compares requested symbols only. The current system does not reconstruct point-in-time index membership, infer cash flows from incomplete statements, purchase alternative data, deploy to AWS or enable live trading.
