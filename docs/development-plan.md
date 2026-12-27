# From PRD v0.4 to acceptance

Reviewed [the requirements](Arcturus-Trader-PRD.md) at main 02a5bf2. The initial UAT milestone cuts across stages 1 and 2. It proves two operator workflows on real services. The next development increment adds paper research and gated execution. Actual broker acceptance remains a separate supervised milestone.

## Paper research increment

The requested items 3–6 below refer to the follow-up work after paper gateway and history setup. The PRD numbers the later AWS and live releases separately. Neither release is enabled here.

| Item | Agent ownership and delivered code | Remaining acceptance |
|---|---|---|
| 3. Market observation | Feed agent owns WebSocket TLS, pacing, Parquet recording, qualification and baseline reads. Integrator owns the opening range scanner and verified historical replay. | Confirm rights, contracts, units and the frozen 20-session comparison on the operator host. |
| 4. AI and risk | Integrator owns evidence, structured opinion validation, usage ledger and budget controls. Broker agent owns AUD sizing, FX and loss constraints. | Approve a model revision, rates and caps. Verify provider usage, timeouts and ledger reconciliation. |
| 5. Automated paper | Broker agent owns the fenced C writer, protection, reconciliation and recovery. Console agent owns readiness, Start, Stop and typed Flatten. | Test the [paper runbook](paper.md) under supervision after review. |
| 6. Evaluation | Integrator owns A–D books, reporting queries and notifications. Console agent owns graph, charts, comparisons, print and CSV views. | Compare with broker statements, validate alerts and collect 60 complete sessions and 200 closed trades per evaluated strategy. |

Use [the operating guide](operations.md) and [verification record](verification.md). The original work breakdown follows for traceability.

## Initial observation decisions and dependencies

- The operator requested the IBKR Web API. Use the Client Portal Gateway with interactive sign-in and MFA. A TWS socket is a different protocol. Re-qualify live feeds before treating any Web API feed as suitable for signals.
- A deployment owns one profile, allowlisted account, database and vault. Connecting observes only, Stop records the existing entry inhibition, and disconnect discards the displayed snapshot. Never claim to have cancelled external orders or flattened holdings.
- Require the operator to confirm existing Massive subscription coverage and local storage rights before a download. Limit this milestone to historical US equity bars. No plan changes, data sharing, live signals or third-party model uploads.
- Keep licensed files on the explicitly configured store. PostgreSQL, authentication and broker monitoring must work without that drive. Use the real broker and Massive for acceptance. Missing credentials or incomplete observations leave their checks pending.
- Secrets are scoped to the environment. Use a provisioning identity only to create missing vault items. Switch to a read-only account for routine bootstrap.

## Original observation swarm

One integrator and three bounded implementation agents work on disjoint paths and commit independently. Each agent owns its tests and contract documentation. The integrator reviews the joined system and records remaining evidence.

| Owner | Parallel work | Handoff and acceptance |
|---|---|---|
| Broker | Client Portal authentication status, exact account and profile check, balances, paged positions, fills, orders | Return masked decimal snapshots or a safe error. Verify expired login, mismatch and reconciliation. No order API. |
| History | Massive aggregates, session boundaries, immutable Parquet, coverage and quota guard | Return a pinned manifest and verified CSV. Repeat a request and confirm reuse. Refuse wrong stores and unsupported ranges. |
| Console | TypeScript operator screens, dark/light theme, account status and data workflow | Exercise sign-in, navigation, Stop, missing states and mobile layout against the API. |
| Integrator | 1Password CLI, Compose, PostgreSQL, FastAPI sessions, audit and command processing, telemetry, end-to-end checks | Freeze API first. Integrate and test each adapter, verify restart, stale requests and isolation, then run operator checklist. |

## PRD acceptance gates

Each row is a separate acceptance gate. Assign one agent per independent work item in a row and reserve a fourth for integration. Development can proceed in parallel. Require the preceding evidence before operator activation. Keep the broker writer disabled throughout observation.

| Gate | Work items for independent agents | Required evidence |
|---|---|---|
| 1. Data qualification (§§5.4–5.6, 8) | Record entitled IBKR streams with pacing and gap recovery. Build the shared research coordinator and storage monitoring. Build a quote-only Databento workflow with an approval ledger. | Validate rights, volume UUID, concurrent reservations, failure recovery, reference mapping and delayed-feed rejection. No unapproved charge. |
| 2. Research (§§4–7) | Build deterministic opening-range candidates and B simulator. Add bounded C analyst and spend ledger after model and caps are approved. Link immutable decisions to graph, timeline and trace. | Reproduce decisions from pinned observations. Verify usage deduplication, timeouts, stale evidence and unknown charges. Compare frozen signals over 20 full sessions per mapping plus disruption cases under §5.6. Inconclusive keeps entries disabled. |
| 3. Paper execution (§§3, 5, 10) | Implement AUD risk and reservations. Build fenced paper-only order writer with protective orders. Integrate Start, Stop and confirmed Flatten with recovery. | Pass feed review first. Exercise late and partial fills, timeouts, restart, disk loss and concurrent Stop. Reconcile one full paper session and explain closing equity before expansion. |
| 4. Evaluation (§§6–7) | Add books A and D. Reconcile P&L, costs, FX and counterfactuals. Add versioned reports, exports and alerts. | Verify against broker statements. Report insufficient evidence until 60 sessions and 200 completed trades per evaluated strategy. |
| 5. AWS paper (§9) | Implement verified S3 copy and rollback. Provision private services and backups. Rehearse gateway recovery and writer handoff. | Both consumers reproduce pinned runs and only one writer can own the account. Approve unattended bootstrap separately. |
| 6. Live (§§3.2, 11) | Independent safety review, operator drills and deployment isolation review | Separate owner approval of limits, evidence and release. No automatic promotion. |
