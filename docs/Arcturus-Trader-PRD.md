# Arcturus Trader

**Product requirements • v0.4 • 27 December 2026 • Proposed for development**

Owner and primary operator — Cam Schmidt  
Initial market — US equities, regular sessions, long only  
Deployment — Local Docker Compose, then AWS Sydney subject to latency testing  
Scope — Independent application sharing a 500 GB market data store with Arcturus research

## 1. Product decision

Build a private web application where one operator can supervise an AI-assisted intraday strategy, inspect every decision and measure whether AI improves net results over a mechanical alternative. The first useful release completes one full paper session, including the decisions to sit out, and explains the closing balance.

The first release connects to IBKR paper for execution and IBKR production for observation. A later release enables production execution through the same controls after separate authorisation. Connecting an account never starts trading. No results automatically promote a strategy to production.

**Success means the operator can answer five questions within two clicks of Overview.**

1. Which account can receive orders right now, and is its state current?
2. What is held, committed, at risk and available?
3. What did the system decide, what evidence did it use and what prevented other trades?
4. Did AI improve returns after execution costs and inference charges?
5. Can I stop new exposure and verify what remains at the broker?

Out of initial scope are derivatives, short selling, overnight strategies, multiple users, automated strategy changes and high-frequency execution. Paper performance is evidence for evaluation, never a guarantee of live performance.

## 2. System boundaries

The scanner, risk calculations, order handling and accounting are deterministic. AI may rank, accept or decline eligible candidates. It receives structured evidence and bounded choices. It cannot submit orders, change limits, select credentials or access the broker directly.

```mermaid
flowchart TD
  M["Massive history"] --> H["Versioned shared datasets"]
  D["Approved Databento history"] --> H
  H --> Q
  I["IBKR real-time feed"] --> S["Market and account snapshots"]
  N["News and filings"] --> S
  B["IBKR positions, funds and orders"] --> S
  S --> Q["Scanner and historical comparisons"]
  Q --> A["AI analyst"]
  Q --> C["Mechanical control"]
  A --> R["Independent risk checks"]
  C --> R
  R --> E["Paper broker or isolated simulator"]
  E -->|Broker orders only| B
  E -->|Simulated fills| V["Isolated virtual books"]
  Q --> J["Decision journal"]
  A --> J
  R --> J
  E --> J
  U["Operator console"] --> G["Run and account controls"]
  G --> R
  G --> E
  J --> U
```

Only the designated broker portfolio sends orders. Simulators update their own books, never the broker snapshot. Each stage writes a durable event and emits OpenTelemetry signals. The journal drives the UI even if the telemetry backend is unavailable.

## 3. Operator experience

Use a responsive browser UI. Persistent header shows environment, masked account, execution permission, engine state, market clock, last broker sync and **Stop entries**. Use explicit PAPER and LIVE labels plus distinct colours. Show New York time with Brisbane equivalents, including early closes and daylight saving. Display stale values with age and a warning. Missing values must never appear as zero.

| Screen | Required content and actions |
|---|---|
| Sign in | Single owner, no registration. Authenticate, expire sessions, sign out and review recent sign-ins. |
| Overview | Net liquidation, allocated equity, buying power, realised and unrealised P&L, open and reserved risk, drawdown, AI spend and budget. See open positions, protective coverage, pending orders, recent decisions and connection health. Start, stop or inspect an incident. |
| Accounts | Select paper or production profile, connect, verify returned account against allowlist, reconcile, inspect permissions and disconnect. Show whether broker login or MFA is required. Never request broker credentials in this form. |
| Decisions | Live stream with time, symbol, setup, portfolio, verdict, primary reason, latency and cost. Filter by date, account, outcome, model, strategy or risk rule. Open a permanent decision URL. |
| Orders and positions | See broker IDs, fills, remaining quantity, protective orders, average price, available funds, currency and external holdings. Inspect discrepancies and jump to the originating decision. |
| Reports | Choose period, account, strategy, portfolio and model. Compare equity curves and drawdowns, drill into trades and export CSV or print a report. |
| Operations | Feed lag, broker heartbeat, auth expiry, queue age, model errors, spend, telemetry status and incident history. Link a trace to its decision. |
| Market data | See active feed, entitlements, stream capacity, quote age, missing bars and qualified strategies. Inspect 20-session comparisons, coverage gaps, purchase estimates, approvals and actual costs. |
| Storage & retention | Show mount health, backend, combined usage and reservations, free space, usage by project and dataset, growth, projected exhaustion, cleanup preview and S3 verification status. |
| Settings | Version risk limits, strategy, model, prompt, pricing, notification targets and budgets. Preview changes and apply to the next run. Allow immediate tightening of limits with audit history. |

Stream updates over server-sent events with cursor recovery. On reconnect, refresh the authoritative snapshot before enabling controls. Display requested and broker-confirmed states separately. The engine continues to manage open positions when the browser closes or the owner signs out.

### 3.1 Control semantics

| Action | Behaviour | Evidence of completion |
|---|---|---|
| Connect | Authenticate the adapter, determine account identity and load balances, holdings, fills and working orders. Default to observation. | Account, mode, sync time and discrepancies visible. |
| Start | Verify active profile, market data, session calendar, risk limits, database, writer ownership, reconciliation and required services. Issue a new run ID. | Running or a list of failed checks. Outside entry hours show Waiting. |
| Stop entries / Off | Immediately inhibit new entries, invalidate queued approvals and request cancellation of working entry quantities. Keep stops, exits, reconciliation and monitoring active. | Show Stopping until cancellations resolve. Then Managing if exposure remains, otherwise Off. |
| Flatten and stop | Separate confirmation names account, positions and quantities. Stop entries, resolve pending fills, close strategy-owned positions and coordinate protective cancellation to prevent reversal. | Flat only after broker confirms zero strategy exposure and no working strategy orders. Otherwise show unresolved exposure and alert. |
| Disconnect / switch | Require Off, no strategy positions or working orders and reconciliation complete. Discard cached account state. | New profile requires fresh connection and explicit start. |

Stop is one click and idempotent. It never waits for an AI call. A command that cannot reach the engine must show **Unconfirmed** with instructions to inspect IBKR directly. Never imply an exchange fill can be undone. A late fill after cancellation enters position management immediately. Do not flatten unrelated holdings. Block trading on symbols with ambiguous ownership.

On restart, broker disconnect, account mismatch or lost writer ownership, inhibit entries. Restore the journal and reconcile before any new run. Re-establish protective monitoring first. Never resume entries automatically after an incident. A running system with no operator session must still honour end-of-day exits.

### 3.2 Production boundary

Use separate deployment profiles, tokens, vaults, broker sessions, databases and telemetry environment labels for paper and live. The UI can select either configured backend through authenticated server routes. It must never swap an active worker's destination. A local installation may run just one profile at a time. In that case show the other as unavailable until its backend starts.

Production observation uses broker read-only settings and an adapter without order-writing capability. For the subsequent live release require a deployment-level enablement, exact account allowlist, recent owner MFA, typed confirmation of masked account suffix and explicit per-session arming. Display projected capital and limits before confirmation. Arming expires at session end or restart. Stop and risk-reducing actions remain available while managing existing exposure. Reject wrong-environment commands server-side even if forged in the browser.

### 3.3 Interface and theme

Build the console with standard shadcn/ui components, React, TypeScript, Vite and Tailwind CSS 4. Start with the sidebar and layout from the [official dashboard blocks](https://ui.shadcn.com/blocks/dashboard). Use only the sections required for this product. Keep FastAPI responsible for authentication and exclude example identities, mock routes and sample data from production. No paid templates or additional design system are required.

**Theme** — Use Zinc surfaces with dark mode on first launch. Offer a light mode and remember the operator’s choice. Define both modes in one global CSS file using semantic shadcn variables. Tweakcn is optional for generating initial values. Commit the variables locally so the console has no runtime dependency on a theme service.

- Use Geist Sans for interface text, Geist Mono with tabular numerals for financial figures and Lucide for icons. Keep tables compact without reducing touch targets.
- Use emerald for gains, red for losses, amber for warnings and blue for information. Pair every colour cue with a sign, icon or label. Keep PAPER and LIVE explicit in both themes.
- Use subtle chart gridlines and consistent series colours. Share theme variables across cards, tables, charts and decision nodes.

| Surface | Reuse |
|---|---|
| Overview and operations | Official shadcn Sidebar, Card, Badge, Alert, Progress and Tooltip. Keep account, environment and Stop visible on small screens. |
| Decisions, orders, fills and data coverage | One TanStack Table implementation with reusable filters, column selection, pagination and a Sheet for details. Use server-side queries for large histories. |
| Performance, costs and feed comparison | shadcn Chart with Recharts. Reuse shared axes, currency and time formatters, theme variables and accessible tabular alternatives. |
| Decision explorer | [React Flow UI](https://reactflow.dev/ui) Base Node with shadcn badges and tooltips. Read-only graph with pan, zoom, fit and node selection. Reuse the details Sheet and render a keyboard-accessible timeline from the same records. |
| Account changes, purchases and flatten | shadcn forms and AlertDialog for consequential confirmations. Stop entries remains a direct action. |

Reuse official blocks and component variants first. Compose them with Tailwind utilities before creating custom components. Keep handwritten CSS in one global entry point for theme variables, base styles and required vendor imports, including the React Flow stylesheet in its documented cascade layer. No page-specific stylesheets, CSS-in-JS or additional UI frameworks. Document exceptions in review. Share status variants across tables, charts and nodes.

**Acceptance** — Verify the first launch uses dark mode and a switch to light mode survives reload. Change a shared status token and confirm the matching table, chart and graph update without component edits. Render Overview, the decision list and the same blocked decision in graph and timeline form at 390 px and 1440 px in both themes. Verify keyboard navigation, visible focus, readable chart labels, persistent account identity and Stop access. Confine overflow to the table or graph. CI flags new stylesheet files outside the approved entry point.

## 4. Decision explorer

The decision page shows a branching graph built from recorded events. Default to the actual path with alternate branches muted. Each node displays verdict, duration and a concise reason. Use labels and icons for passed, blocked, skipped, pending, failed and expired. A compact timeline provides the same information on mobile.

**Illustrative decision D-1042 • AVGO • Paper • No order**

```mermaid
flowchart TD
  A["09:50 ET • Opening range breaks"] --> B{"Fresh data?"}
  B -->|No| X["Expire signal"]
  B -->|Yes| C["Volume and market filters pass"]
  C --> D{"AI recommendation"}
  D -->|Pass on trade| Y["Log skipped opportunity"]
  D -->|Accept| E{"A$15 planned risk fits?"}
  E -->|No| F["Blocked • A$6.50 available"]
  E -->|Yes| G["Revalidate and reserve"]
  G --> H["Submit and reconcile"]
  F --> I["Track hypothetical outcome"]
  Y --> I
  classDef taken fill:#dbeafe,stroke:#2563eb,color:#172554
  classDef blocked fill:#ffedd5,stroke:#ea580c,color:#7c2d12
  class A,B,C,D,E,I taken
  class F blocked
```

For this example, A$50 daily allowance less A$31.50 realised losses and A$12 outstanding risk leaves A$6.50. This proposed order fails at its requested size. Any resized proposal needs a distinct linked evaluation.

Selecting a node opens its timestamped inputs, data age, measured value, threshold, rule version, outcome and evidence links. AI nodes add provider, model, prompt version, structured recommendation, short evidence-based rationale, cost and latency. Never display private reasoning or request hidden model deliberations. Execution nodes show order revisions, partial fills, protective coverage, exit and net result.

Freeze the original evidence. Outcomes and later replays appear in a separate panel. Mark counterfactuals as simulated, show unavailable evidence explicitly and never backfill a decision with later news. A retry creates a linked attempt. No duplicate orders or overwritten histories.

## 5. Trading requirements

### 5.1 Market and account state

- Use IBKR for live inputs and the shared store for historical features under §5.4. Require confirmed real-time entitlement, fresh data and complete inputs. Record provider, feed, timestamps, sequence where available and gaps. Block affected entries on stale, delayed, frozen or incomplete data.
- Start with a versioned liquid US equity universe and a 15-minute opening range. Candidate occurs on the first completed five-minute close above the range high. Earliest confirmation is 09:50 ET. Use the next executable quote after processing latency. Do not fill at the confirming close.
- Record relative volume against prior sessions at the same time, spread, VWAP distance, volatility, sector strength and market direction. Optional news and SEC events require publication and first-seen times. Treat external text as untrusted data.
- Historical comparisons use only prior observations available at decision time. Show sample size, dates, setup definition, net expectancy, stop-first frequency and uncertainty. Show insufficient data when unsupported. Use point-in-time membership and split handling for historical evaluation.
- Snapshot broker cash by currency, net liquidation, available funds, buying power, holdings, working orders, fills, commissions and FX. Include external exposure in concentration tests. Reconcile on connect, execution events, periodic refresh and recovery. Never assume an empty portfolio on failure.

### 5.2 Analyst contract

A valid response references a candidate ID and enumerates ACCEPT or PASS, evidence IDs, reason codes, concise rationale, invalidation conditions and expiry. Optional confidence is a model score until calibrated. Reject invented IDs, malformed output, expired results and unsupported actions. A timeout records no trade for the AI portfolio. Mechanical comparisons continue independently. No silent model fallback.

### 5.3 Risk policy

Proposed paper defaults are configurable experiment parameters. Production needs its own reviewed limits.

| Constraint | Initial policy |
|---|---|
| Allocation | A$5,000 internal ledger, capped by actual broker capacity |
| Planned loss | 0.25% of current allocated equity per entry, never over 0.50% |
| Loss stops | 1% of session opening equity per day and 3% of week opening equity per week |
| Exposure | Up to three positions, 1× gross including working entries, whole shares, long only |
| Concentration | Proposed 40% sector cap on allocated equity. Reject unknown classifications until resolved. |
| Session | No new entries in final 30 minutes. Begin flattening 10 minutes before scheduled close. Escalate unresolved exposure five minutes before close. |

Use AUD for risk accounting. Preserve native amounts and timestamped FX. For each horizon subtract realised losses net of fees, ignoring realised gains for replenishment, plus open loss to stressed exit from cost basis and reserved pending risk. Avoid double-counting filled quantities. Also stop entries when marked equity breaches either floor. Size down to the smallest capacity across stop distance plus costs, remaining budgets, buying power, gross and sector limits. Reject zero quantity. Stops cannot guarantee a loss ceiling through gaps or halts.

Reserve risk and issue one unique order intent transactionally. Recheck current run, account, freshness and limits immediately before dispatch. Serialize entry dispatch against Stop. Reconcile unknown submissions by durable order reference before any retry. Require broker-held protective orders where supported, verify coverage after every partial fill and inhibit new entries on any coverage gap. If protection cannot be restored, attempt a controlled exit and alert. A risk limit must never prevent a valid risk-reducing exit.

### 5.4 Market data routing

| Provider | Assigned role | Boundary |
|---|---|---|
| IBKR TWS API / Gateway | Live US equity bars, quotes, limited tick streams, account state and execution | Verify live API permissions and paper sharing for the selected session. Never substitute delayed or frozen prices. |
| Massive | Retain the existing Developer subscription for historical bars, entitled trades, reference data and routine replenishment | No plan change. Use completed historical sessions for screening and baselines. Keep delayed observations out of current-session triggers and execution. |
| Databento | Selectively purchase missing historical data and validation samples | Historical only. Prefer EQUS.SIP for comparable consolidated coverage where supported. Check exact schema, dates, venue scope and licence before quoting. |

**Daily workflow**

1. Before the open, rank the point-in-time universe from completed history and available catalysts. Freeze the selection inputs and record changes to the watchlist. Prioritise holdings, protective monitoring and benchmarks before new candidates.
2. Target up to 50 candidates, 15 benchmarks, 10 position-monitoring lines and 10 additional quote lines, leaving 15 spare on a 100-line account. These are planning allocations. Count actual subscriptions including concurrent TWS use and distinct bar and quote requests. Deduplicate subscriptions and reduce coverage when needed. Expose exclusions and reasons.
3. Warm up subscriptions before trading. Respect the broker’s rolling pacing limits, including no more than 60 new real-time bar requests per 600 seconds. Stagger reconnects. Aggregate five-second trade bars into completed one- and five-minute intervals. Request eligible tick streams only for top candidates within the actual cap (initial assumption five). Require a current bid and ask before execution. Never infer a full tick tape from sampled updates.
4. Reject new candidates until their opening range and lookback are complete. Record rotation gaps. On disconnect suspend entries, preserve protective management and reconcile before resuming. After close, replay the wider universe using available historical coverage to estimate missed setups separately from model rejections.
5. Store UTC event and receipt times, event-time quality, provider instrument mapping, session, price adjustment, volume units, trade filters and schema revision. Where a source timestamp is unavailable, label receipt time explicitly. Block features requiring unavailable timing precision.

Each strategy version declares required features, allowed live and historical feeds, resolution, freshness and validated mappings. An observation run can collect diagnostics before qualification. A strategy requiring unavailable depth, trade counts or tick sequencing stays research-only until validated. No automatic provider switch, subscription upgrade or purchase.

### 5.5 Historical acquisition and training economics

Check both projects’ manifests first. Reuse compatible partitions and check included Massive history before requesting a paid quote. Keep provider-specific datasets distinct even when the symbol and date match. For each gap show the missing coverage, intended experiment, provider, dataset, schema, symbols, UTC interval, estimated uncompressed billable bytes, projected storage and USD estimate from Databento Historical.metadata.get_cost. Use aligned boundaries where practical and show any extra coverage. A quote must never initiate delivery.

Require explicit approval of the request fingerprint and spend ceiling before a paid download. The proposed initial shared ceiling is US$250, inactive until configured by the owner. Reserve against both projects’ budget and the 500 GB storage limit atomically. If a request changes or the estimate exceeds approval, stop and re-quote. Chunk large acquisitions, verify each part and reconcile usage before retries. Show unknown charges as pending. Quoted cost is an estimate. Do not promise an exact invoice cap.

Report one-off purchases, recurring subscriptions, local or hosted training compute, AI inference and brokerage separately. Show full and incremental costs in USD and AUD. Count each shared download once and attribute reuse without recharging. A training or replay run pins the input manifest and logs cache hits, compute time, model revision and any new data expense. Local replay must work without vendor requests once inputs are pinned. Report monthly provider charges from actual entitlements and invoices. Do not assume non-professional eligibility.

### 5.6 IBKR compatibility test

Collect 20 full regular trading sessions in observation mode for each strategy and feed mapping. Freeze a representative liquid universe, session dates, strategy version and thresholds in advance. Include benchmarks, different listing networks and high-volume opens. Record disruptions and missing windows, including reconnects. Never drop failed sessions to improve results. Test half-days, halts and clock transitions separately.

Compare the live IBKR recording with the consolidated history actually used for training. Use Massive for covered periods and approved Databento samples for missing detail. Compare each training source separately. Align identifiers, splits, regular-session clock, bar boundaries, volume units, trade conditions and correction policy. Keep original and normalised versions. Use identical strategy code, starting account, execution assumptions and fixed AI fixtures. Never leak corrected data into the original live record.

| Metric | Proposed acceptance test |
|---|---|
| One-minute close | 95th percentile absolute difference ≤ 2 bps |
| Session-to-date VWAP at minute closes | 95th percentile absolute difference ≤ 5 bps |
| Regular-session volume | 95th percentile absolute relative difference across symbol-days ≤ 5% |
| Signal agreement | ≥ 98% of the union of triggered symbol, side, setup and decision-bar keys must match on both feeds. Exclude mutual inactivity. |
| Missing expected bars | < 0.1% of reference bars expected during subscribed windows. Exclude documented halts and genuine no-trade intervals. |
| Entry and outcome changes | Review each unmatched trade, sizing change and material fill difference. No unexplained material discrepancies. |

For positive reference values use absolute error divided by reference, multiplied by 10,000 for basis points. Flag invalid denominators separately. Compute VWAP from comparable traded value and volume, using volume-weighted sub-bars if needed. Do not substitute closing prices for trade-weighted prices. Report counts, per-symbol and daily breakdowns, adverse outliers and missing reference coverage. Insufficient observations or no signals produce Inconclusive.

The report compares paired net P&L, drawdown, turnover and slippage, with links to divergent decisions. Separate signal differences using common fill assumptions from a second replay stressing actual quote differences. Require review of material P&L divergence even when aggregate thresholds pass. Publish Pass, Fail or Inconclusive for each strategy and mapping. Only Pass enables automated paper entries. This qualification precedes the separate 60-session performance review. Material feed, schema or feature changes invalidate affected mappings and require retesting. Continue monitoring daily and suspend affected entries on material drift.

## 6. Performance and experiment design

Maintain four isolated portfolios per experiment, each starting with the same allocation and observing the same timestamped market events.

| Portfolio | Variation | Question |
|---|---|---|
| A | Mechanical opening-range breakout | How does the basic rule perform? |
| B | A plus deterministic context filters | Do the additional filters help? |
| C | B plus AI acceptance or rejection | Does selection improve net outcomes? |
| D | C plus bounded account-aware ranking and exit choices | Does portfolio discretion improve results? |

First ship B and C. Run C against IBKR paper and run both B and C in the same quote-based simulator for fair attribution. Add A and D next. Keep D's sizing and exit options bounded by the risk engine. A separate experiment is required to distinguish ranking from exit effects. The actual broker book and each simulated book have independent reservations. Never sum their P&L.

### Report definitions

- **Daily reconciliation** shows opening and closing equity, cash flows, realised and unrealised changes, commissions, FX effects, unexplained differences and outstanding positions. Net trading result equals closing equity less opening equity less net external contributions. Reconcile against broker values and avoid deducting commissions twice.
- **Performance** shows cumulative and daily returns, peak-to-trough drawdown, trade count, win rate, mean net P&L per closed trade, profit factor, holding time, exposure and turnover. Use time-weighted returns when external flows occur. Undefined ratios display unavailable. Show marks and timezone.
- **AI contribution** compares C minus B and D minus C by paired session, including no-trade days. Show gross trading result, net trading result, incremental AI cost and net contribution after AI. Report shared data and hosting separately with an optional fully loaded view. Preserve USD invoice amounts and convert for AUD comparisons.
- **Decision quality** groups candidates by outcome, setup, market regime and reason. Replay all rejected candidates using the same entry delay, price, fee and exit rules. Report avoided losses and missed gains separately. A hypothetical opportunity is never booked as realised performance.
- **Execution quality** compares IBKR fills with decision-time quotes and modelled fills. Show spread, fill ratio, delay, slippage, rejected orders and partial fills. Model the ask for buys and bid for sells plus stress assumptions. Do not subtract embedded spread again.
- **Exports** include report version, account alias, filters, data cutoff, currency, run IDs and reconciliation status. Support daily, weekly, monthly and custom periods. Deliver browser print view and CSV for summaries, trades, decisions and AI usage. Keep corrections as revisions.

Review after at least 60 sessions and 200 completed trades per evaluated strategy. Report paired daily confidence intervals using session blocks, sensitivity to costs, concentration of results and drawdown. Flag insufficient evidence when uncertainty is high. Freeze rules before forward evaluation and start a new cohort on material changes. This review does not enable live execution.

## 7. OpenTelemetry and AI cost accounting

Instrument the first runnable slice, including replay. Export OTLP traces, metrics and structured logs through a Collector. Start a trace for each candidate evaluation. Link later order, fill and exit traces to the decision across asynchronous boundaries. Use separate traces for sign-in, control commands, reconciliation and report generation. Preserve trace IDs in the business journal. Never rely on sampled traces for audit or billing.

| Signal | Minimum coverage |
|---|---|
| Spans | Snapshot, scan, historical lookup, AI request, validation, risk rule group, reservation, dispatch, acknowledgement, protection, fill, reconciliation, export |
| Metrics | Feed and broker age, queue depth, decision latency, blocked entries, protective gaps, order errors, reconciliation drift, AI tokens, cost, budget remaining and exporter drops |
| Logs | State changes, authentication outcomes, operator actions, timeouts, retries and incidents with correlation IDs |
| Dimensions | Service, version, environment, portfolio, strategy, provider, model and bounded outcome codes. Keep order, decision and account identifiers out of metric labels. |

Pin GenAI semantic convention versions. Disable prompt and response capture in telemetry. Redact headers, credentials, raw account numbers and sensitive payloads before export. Use bounded asynchronous queues. Collector loss warns and counts dropped telemetry. Journal failure blocks new orders while protective management continues.

### Spend ledger

Persist each provider attempt with internal attempt ID, provider request ID when available, decision, purpose, model revision, timestamps, token classes, tool fees, rate-card version, native cost, FX, status and reconciliation state. Include retries, failures with billable usage, skipped trades and reports. Track shared calls once and allocate explicitly. Classify replayed cached fixtures separately from new provider charges.

Compute cost from mutually exclusive billable units times versioned rates plus applicable fixed charges. Do not charge cached tokens twice or add reasoning tokens twice when included in output. Preserve unknown usage as pending. Reconcile against provider usage or invoice exports and record adjustments.

**Budget controls** require configured daily and monthly caps before paid calls. Atomically reserve the maximum allowed call cost, including output ceiling and tool limits. Settle against actual usage and retain conservative reservations for unresolved calls. Warn at 80%, refuse calls that would exceed either cap and show the reset time. Exhaustion blocks new AI-dependent entries. Deterministic exits and Stop remain available. Show spend today, month to date, cost per candidate, cost per executed trade and provider breakdown.

**Acceptance fixture** — At synthetic rates of US$2 per million uncached input tokens and US$8 per million output tokens, 1,000 input and 250 output cost US$0.004. Two distinct billable attempts cost US$0.008. Redelivery of either usage event must leave the total unchanged.

### Operational objectives

Proposed targets under a documented local load of 100 simulated symbols and 10 concurrent candidate evaluations. Size the actual IBKR watchlist under §5.4. Measure at p95. Show journalled changes within two seconds and acknowledge the local stop latch within one second, independent of broker cancellation time. Initially reject entry quotes older than two seconds. Require healthy broker connectivity and a completed current reconciliation. Configure field-specific freshness limits to match verified adapter update cadence. Test stale, delayed and out-of-order inputs explicitly.

Alert in the UI and through a configured out-of-band channel for unprotected positions, lost broker connectivity with exposure, order ambiguity, account mismatch, failed flattening and unavailable risk state. Deduplicate by incident and record acknowledgement and recovery. Test delivery before unattended paper use.

Include feed age, subscription usage, pacing errors, missing bars, mapping status, purchase reservations, actual data spend and cache reuse in operations telemetry. Keep raw symbols and individual order identifiers in the journal rather than metric labels.

## 8. Local development, access and secrets

Use a single repository, one application image and a modular Python backend. FastAPI serves a compiled React/TypeScript interface and a single trading worker runs from the same image under a different command. PostgreSQL stores the journal, account snapshots, command queue, cost ledger and read models. Use database transactions, unique constraints and one fenced order writer per account. Read partitioned Parquet through the shared store in §8.1. No Redis, Kafka, Kubernetes or separate frontend server is required.

The default Compose stack is web, worker, PostgreSQL and OpenTelemetry Collector. A short-lived bootstrap job resolves required values. Use a local rotating diagnostic exporter by default. An optional observability profile adds a visual trace and metrics backend. The product's own decision graph and spend reports work without that profile.

### Local contract

Docker with Compose and an authenticated IBKR Gateway or TWS session for broker use are the host prerequisites. Fixture replay needs no broker installation or paid model. The following commands are implementation targets.

```sh
docker compose up --build
docker compose run --rm worker replay --fixture opening-range
docker compose --profile observability up -d
docker compose down
```

A clean start runs migrations once, checks readiness and serves the console at http://127.0.0.1:8080 in Off mode. Bind only to loopback locally. Preserve PostgreSQL volumes across restarts. Replay uses a separate namespace with broker writes disabled. Provide a deterministic model stub and recorded data fixtures.

The entire local .env contract is exactly two keys.

```dotenv
OP_SERVICE_ACCOUNT_TOKEN=
OP_VAULT=
```

OP_VAULT is the application's vault name selector. Use a dedicated read-only service account scoped to that vault. Pass the token only to bootstrap via an explicit Compose environment mapping. Never apply env_file globally. Keep .env out of Git, build contexts, logs and support bundles. Restrict file access to the owner. Treat local Docker administrators as privileged.

Resolve an allowlisted manifest with 1Password CLI or SDK at startup. Supply each container only its required secrets through separate memory-backed mounts with restrictive permissions. Do not generate persistent plaintext env files. Keep database credentials, session keys, owner authentication material, provider keys and alert credentials in 1Password. Keep non-secret defaults in versioned configuration and operator settings in PostgreSQL. Report missing item names only. On lookup failure do not authorise a new trading run. Rotate through controlled reload and reconciliation. Test bootstrap on Docker Desktop and Linux.

Use local owner password verification against an Argon2id hash provisioned through 1Password, server-side sessions, HttpOnly SameSite cookies, CSRF protection, rate limits and audited session revocation. Require MFA for production access. Use HTTPS and Secure cookies for remote access. Permit local HTTP only on loopback for fixture and paper development. Never expose the broker socket publicly.

**Broker session dependency.** The app connects to an already authenticated IB Gateway or TWS socket. Support host.docker.internal with a Linux host-gateway mapping and restrict trusted clients. The operator completes broker login and periodic reauthentication through IBKR. A stored password cannot substitute for broker MFA. Surface reauthentication required, send an alert and pause entries until reconciliation. Prove restart and session recovery before unattended operation.

### 8.1 Shared development storage

On the M4 Pro MacBook Pro, allocate **500 GB total** (500,000,000,000 bytes) of the 2 TB external drive to Arcturus Trader and Arcturus research (ml-trading) together. Enforce the ceiling in software. Do not repartition the drive or touch unrelated files.

Keep source, Docker images, bounded telemetry, PostgreSQL, broker state and decision journals on the internal SSD. Journal the measured inputs, rule versions, account snapshot and dataset references needed to explain every decision. Store large supporting market windows externally. Exclude historical data from image builds.

**Proposed allocation** — category amounts guide planning. Enforce the combined limit across both projects.

| Category | GB | Retention |
|---|---:|---|
| Daily and minute bars | 75 | Prioritise market-wide history. Read the same partitions in both projects. |
| Trades and quotes | 200 | Fetch selected symbols and sessions. Stream and filter full-market files when necessary. |
| Features and research runs | 100 | Share versioned features and pin published experiment inputs. |
| Trader evidence and replay | 50 | Pin evidence for accepted and rejected trades. Reference existing partitions first. |
| Scratch and cache | 25 | Include downloads, Parquet conversion, DuckDB spill and failed jobs. |
| Safety headroom | 50 | Reserve for evidence and recovery. Stop routine growth at 450 GB. |
| **Combined** | **500** | **One allocation for both projects.** |

**Mount and startup.** Use a dedicated directory, proposed host path `/Volumes/Arcturus/ArcturusData`, mapped to `/data`. Configure the actual path and expected volume UUID in non-secret host settings and a Compose override. Keep .env unchanged. During one-time explicit setup verify the mounted volume and register a unique store marker. Never initialise an absent mount automatically.

```yaml
# Service-level mount for the shared writer in the external data profile
volumes:
  - type: bind
    source: /Volumes/Arcturus/ArcturusData
    target: /data
    bind:
      create_host_path: false
```

Keep the console, broker supervisor and fixture replay independent of this mount. A single coordinator in the shared Compose profile owns writes and quota reservations for both projects. Run it once using the application image. Give analytics consumers read-only access to published partitions and reserve job-specific scratch space before processing. Neither project's teardown can remove shared data.

**Stable relative keys** — use identical keys on disk and under the S3 prefix. Persist dataset IDs and revisions in the journal, never absolute Mac paths.

| Prefix | Purpose |
|---|---|
| `market-data/{provider}/{dataset}/date=YYYY-MM-DD/{part}.parquet` | Provider-specific partitions under massive, ibkr or databento with immutable versioned filenames |
| `derived/{feature-set}/{version}/` | Reusable computed features |
| `research/{run-id}/` | Research experiments and backtests |
| `trader/{run-id}/` | Trader replay and evidence |
| `manifests/` | Dataset revisions, dependencies, checksums and publication records |
| `tmp/` and `cache/` | Disposable local working space excluded from migration |

Before fetching, check coverage by provider, dataset, session, symbol set, adjustment policy and schema. Combine concurrent requests and fetch only missing coverage. Stage files, validate row counts, time bounds and SHA-256, then publish the manifest last. Readers pin one revision per run. Corrected data creates a new revision. Protect references from both projects during cleanup.

### 8.2 Capacity and failure behaviour

- Count all managed bytes plus unconsumed reservations once across both projects. Reserve peak temporary and final space atomically. Preserve a proposed 20 GB physical free-space floor for the drive. Bound streaming writes in chunks. Reject work that cannot fit.
- At 350 GB warn. At 425 GB remove only unpinned disposable cache and expired scratch files. At 450 GB refuse routine growth. At 475 GB pause new entries and bulk writes, leaving emergency space for final evidence. Never exceed 500 GB. Apply the stricter limit if unrelated drive use reduces available capacity.
- Check mount identity, marker, write health and capacity at startup, periodically and before each new entry or bulk job. Export health, usage, reservations, cleanup and failures via OpenTelemetry. A stalled drive must never block the broker supervisor.
- If the drive is absent, incorrect, read-only or disconnected, halt bulk work and apply Stop entries semantics. Invalidate queued signals. Continue protective exits, reconciliation and internal journalling. Alert and flag any missing evidence interval. Never redirect bulk writes to the internal SSD.
- After reconnecting, verify identity, reconcile partial files and reservations, validate manifests and reconcile broker state before explicit restart. Keep a separate verified backup of irreplaceable evidence before production.

## 9. AWS migration

### 9.1 Move storage independently of compute

Both projects use a common interface for coverage, range reads, reservations, publication and verification. Implement filesystem and S3 adapters. Switch the backend and root in non-secret settings. Both applications can run on the Mac against S3 before compute migrates. Count external cache within the same local limit. Without a cache, stream reads and refuse jobs requiring unavailable scratch space.

1. **Inventory.** Dry-run the transfer by prefix with counts, bytes, dependencies and missing checksums. Confirm data rights, private bucket, encryption, versioning and scoped access.
2. **Copy.** Preserve relative keys. Skip verified matches, resume interrupted uploads and flag conflicting content. Exclude temporary data, secrets and volume markers. Leave source files intact.
3. **Verify.** Compare byte lengths and SHA-256 for every object. Validate row counts and time coverage. Publish destination manifests only after dependencies pass. Each project must reproduce its own pinned local replay from S3 using fixed model fixtures. Compare signals, decisions and P&L.
4. **Switch.** Pause both projects' writes, transfer the final changes and verify again. Point both clients at the same manifest revision. Start read-only, then enable a single S3 publisher with conditional publication to prevent stale updates. No strategy changes are required.
5. **Roll back.** Keep the local source read-only through acceptance. Freeze S3 writes, restore and verify any newer committed objects within budget, then switch both clients together. If capacity is insufficient, stay read-only and report the shortfall. Never delete local source data automatically.

### 9.2 Move application services

Reuse the same image and configuration schema. Start with a private ECS service for web, one worker task per execution account, RDS PostgreSQL, private S3 for Parquet and report archives, and an OTLP Collector forwarding to an approved backend. Use private network access and TLS. Run IB Gateway on a restricted host with an operator-accessible authentication path. Validate gateway hosting, data entitlements and US market latency before choosing the final region.

Keep application secrets in 1Password. For the initial AWS deployment inject the scoped bootstrap token at task launch through an authenticated operator workflow into temporary memory, never task-definition plaintext. For automatic restarts, the proposed option is an IAM-restricted AWS Secrets Manager copy of the bootstrap token only. This is an explicit exception requiring owner approval. Without it or another approved bootstrap mechanism, require operator-assisted restarts. Vault name remains non-secret.

Use a new fenced writer epoch on takeover. Never allow overlapping local and cloud writers. Stop local entries, finish or reconcile outstanding orders, revoke local execution access, restore the journal, verify account and balances in observation mode, then arm paper explicitly. Rollback uses the same sequence in reverse. Rehearse encrypted backup restore, failed deployment and lost gateway recovery before live release.

## 10. Persistence and API contract

| Record | Invariant |
|---|---|
| Run and profile | Immutable environment, account alias, allocation, calendar, strategy, model, prompt, limits and configuration versions |
| Snapshot and candidate | Immutable as-of evidence, source and receipt times, symbol and feature versions |
| Decision and node | Parent IDs, branch, observed values, threshold, reason, status, timings, evidence references and trace ID |
| Intent, reservation, order and fill | Unique client reference, account, worker epoch, broker identifiers, quantities, fees, native currency and immutable events |
| Feed qualification | Strategy and mapping versions, provider pair, cohort, manifest revisions, daily metrics, exceptions, review and validity |
| Data acquisition | Unique request fingerprint, quote, approval, budget and disk reservations, actual charge, dataset revision and consuming projects |
| Model attempt and usage | Unique attempt, rate version, reservation, settlement and adjustment history |
| Command and audit event | Actor, account, expected run version, idempotency key, requested action, acknowledgement and observed result |

Store UTC instants, exchange session date and decimal financial values. Preserve source records for each published report. Start with 30 days of operational telemetry and retain the experiment journal through evaluation. Decide live retention and market-data redistribution rights before production. Restrict raw licensed data and avoid sending it to model providers without confirmed rights.

Minimum routes cover session login/logout, account connect/reconcile/disconnect, run start/stop/flatten, current snapshot, event stream, decision detail, usage and report exports. Mutations require authenticated scope, expected profile and state version, plus idempotency key. Reject stale commands with a conflict and return current state. A stop must still inhibit the named active account if the browser's display version is stale. Never redirect a command to another account.

## 11. Delivery sequence and acceptance

| Stage | Deliverable | Exit test |
|---|---|---|
| 1 • Local vertical slice | Compose, 1Password, official shadcn/ui dashboard layout and Zinc theme, login, journal, telemetry, fixture replay, React Flow UI graph and cost ledger | One command starts from clean volumes without a drive. Test wrong-volume rejection, duplicate downloads and a near-capacity reservation race. A fixture shows an accepted and a blocked decision, a trace and exact cost without external orders. |
| 2 • Observation | IBKR streaming and account observation, Massive backfill, Databento quote workflow and compatibility report | Verify delayed-feed rejection, wrong account, expired login, duplicate acquisition and unapproved purchase blocking. Complete §5.6 before automated paper entries. Read-only adapter cannot submit even through direct API calls. |
| 3 • Paper execution | Scanner, B/C comparison, controls, reservations, broker protection and reconciliation | Unplug the drive mid-position and verify exits continue while new entries stop. Stop during inference prevents dispatch. Simulate late fill, partial fill, restart, broker timeout and duplicated callback without duplicate exposure. |
| 4 • Evaluation | Reports, A/D portfolios, rejected-trade and missed-universe replay, data and AI spend caps and alerts | Daily report balances to broker or explicitly flags drift. Exports reproduce displayed totals. Budget exhaustion cannot disable exits. |
| 5 • AWS paper | Deployment, gateway, backup, monitoring and controlled takeover | Verify migration and rollback for both projects, including interrupted transfers and checksum mismatch. Restore a paper run, prove one writer, test reauthentication and roll back without sending a duplicate order. |
| 6 • Live execution | Separate approved release with production arming and limits | Owner approves limits and evidence. Rehearse controls with a simulator, verify deployment isolation and require a separate explicit decision before any real order. |

**Release blockers** include any cross-account order, duplicate submission, unverifiable account state accepted for entry, leaked secret, unexplained loss of decision history, unreported protective failure or a false Flat status. A profitable result cannot waive these tests.

**Before implementation**, confirm market data entitlements and provider data-use rights. Before paid inference, choose the initial model and spend caps. Before AWS unattended operation, settle bootstrap and broker reauthentication. All other defaults above are proposed and versioned.

## 12. Implementation references

- [Original day-trader skill](https://github.com/Jakeschincariol/day-trader-skill) and [historical replay implementation](https://github.com/Jakeschincariol/day-trader-skill/blob/main/trader-timemachine/timemachine.py)
- [Massive stock data plans](https://massive.com/pricing?product=stocks)
- [IBKR authentication cycle](https://www.interactivebrokers.com/docs/third-party-integrations/tws-settings/daily-weekly-reauthentication) and [paper execution limitations](https://www.interactivebrokers.com/support/faq/content/limitations-paper-trading-account-35807733)
- [1Password service accounts](https://developer.1password.com/docs/service-accounts/use-with-1password-cli/)
- [OpenTelemetry GenAI example](https://opentelemetry.io/docs/demo/services/agent/)
- [ECS secret injection and rotation](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/secrets-envvar-secrets-manager.html)

- [Official shadcn/ui dashboard blocks](https://ui.shadcn.com/blocks/dashboard), [theming](https://ui.shadcn.com/docs/theming) and [optional Tweakcn editor](https://tweakcn.com/)
- [React Flow UI](https://reactflow.dev/ui) and [Base Node](https://reactflow.dev/ui/components/base-node)
- [IBKR line limits](https://www.interactivebrokers.com/docs/market-data/market-data-lines) and [five-second bars](https://www.interactivebrokers.com/docs/tws-api/doc/md/5-second-bars)
- [Databento consolidated SIP](https://databento.com/docs/datasets/equs-sip) and [historical cost estimates](https://databento.com/docs/api-historical/metadata/metadata-get-cost?lang=python)
