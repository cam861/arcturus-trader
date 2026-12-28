# Arcturus Trader · IB Gateway migration

**Product requirements · Draft v0.1 · 28 December 2026**

**Owner** Cam Schmidt · **First release** Local, supervised IBKR paper trading

## 1. Decision and scope

Move the paper worker from Client Portal Gateway (Web API over HTTPS and WebSocket) to **IB Gateway running the TWS socket API**. The operator signs in through IB Gateway. Arcturus owns connection recovery, account reconciliation, feed subscriptions and supervised paper orders. The full Trader Workstation desktop is optional.

Make the change before collecting the 20 qualifying sessions. This implements the broker direction in the [product PRD](Arcturus-Trader-PRD.md) §§3, 5.4–5.6 and 8. Keep the [current Web API deployment](ibkr.md) available for controlled rollback. Leave production observation on its existing isolated read-only path. Live execution, AWS deployment, unattended trading, credential automation, subscription purchases and strategy or risk changes are outside this release.

### Why move now?

The [Web API session](https://www.interactivebrokers.com/docs/web-api/authentication/faq) can expire after minutes of inactivity or at a daily reset. A sleeping Mac also suspends the worker. Today a failed idle connection can require **Connect** again. Meanwhile a connected account can lack usable quotes or USD/AUD conversion. These failures require different remedies.

On an awake host, aim to recover routine interruptions without operator action and plan for [weekly interactive reauthentication](https://www.interactivebrokers.com/docs/third-party-integrations/tws-settings/daily-weekly-reauthentication) with daily auto-restart. IBKR can still request an earlier login. A sleeping or powered-off host cannot supervise positions or send alerts.

### Release outcomes

| Operator need | Proposed acceptance target |
|---|---|
| Leave observation running between logins | Observe seven consecutive calendar days spanning a scheduled restart and a weekly login boundary. Record every interruption, manual action and time to recovery. Investigate any unscheduled manual reconnect before sign-off. |
| Recover without guessing | In ten controlled interruption drills with the five-symbol watchlist, restore reconciled observation within 60 seconds of an authenticated gateway becoming available. Measure quote recovery separately during market hours. |
| Know when to intervene | Within 30 seconds of detecting an actionable incident on a running host, show the cause and next step and submit a deduplicated alert to the configured channel. Record delivery failures and recovery. |
| Keep control of risk | Zero automatic Starts, duplicate submissions, cross-account writes, false Flat states or silent acceptance of stale inputs across the acceptance suite. Any occurrence blocks release. |

## 2. What the operator sees

1. Sign in to **Paper Trading** in IB Gateway and complete any MFA. Open Accounts and choose **Connect**. Show the transport, PAPER label, masked account, last successful reconciliation and age. Connect starts observation only.
2. Show gateway connectivity, IBKR upstream connectivity, account reconciliation, USD/AUD, real-time benchmark and execution permission separately. A green socket alone must never imply readiness. Show the last valid observation time and mark unavailable values unknown.
3. On a brief outage, display **Reconnecting**, last attempt and next retry. On confirmed expiry, show **Sign in to IB Gateway**. Where the cause is uncertain, show **Check IB Gateway** and the last safe diagnostic. Distinguish account mismatch, competing login, API settings, stale FX, pacing and missing data rights when evidence permits.
4. After recovery, show **Observing** or **Managing existing exposure**. List any unresolved orders and missing protection first. Require a new **Start paper** after any broker interruption. Browser logout or closing the dashboard must leave supervision running.

### Phone access and market data

IBKR permits [one brokerage session per username](https://www.interactivebrokers.com/docs/web-api/authentication/multiple-sessions). Keep the machine on the paper username and the phone on the personal live username. Never take over a competing session automatically.

With [shared subscriptions on different devices](https://www.interactivebrokers.com/support/faq/content/live-paper-accounts-open-different-23298934), a live phone login can deprive paper of real-time quotes while the socket stays connected. Rehearse this in observation mode during market hours. Show the affected lines, suppress entries and suggest checking live logins and paper sharing. Verify recovery after logout.

If simultaneous real-time quotes are required, the owner can add a second live username to the same account, subscribe it separately to Networks A/B/C and share that user's data with paper. Keep that donor username signed out of live trading during paper use. Confirm costs and permissions before purchase. The single-subscription path remains supported with the stated limitation.

## 3. Required behaviour

### Connection and recovery

- Select one transport per deployment. Existing deployments retain Web API until explicitly migrated. Run IB Gateway on an awake, trusted host with an interactive login path. Schedule auto-restart outside strategy hours. Keep the gateway socket private to the worker through host firewall and trusted IP restrictions. Document Docker Desktop and Linux host access. Never expose it to the LAN or internet.
- Keep **Read-Only API** enabled during observation and feed qualification. In [API settings](https://www.interactivebrokers.com/docs/tws-api/doc/api-settings), verify the socket port (paper default 4002). Configure the worker with the host, port and a stable, unique nonzero client ID. A port or client ID cannot establish account identity. Keep the exact allowlist in the existing vault and all IBKR passwords and MFA outside Arcturus.
- A single worker owns the connection. Wait for the API handshake and [next valid order ID](https://www.interactivebrokers.com/docs/tws-api/doc/next-valid-id), verify the exact allowed paper account and reject ambiguous or mismatched identities before displaying financial data. Discard callbacks from previous connection generations.
- On socket loss, missed heartbeat, host wake, worker restart or upstream loss, invalidate affected data, inhibit entries and void queued approvals immediately. Retry transient failures with backoff and jitter capped at 30 seconds, including while idle after Connect. Honour explicit Disconnect. Stop automatic attempts on identity mismatch or confirmed operator intervention. Never force a login.
- Handle [IBKR connectivity events](https://www.interactivebrokers.com/docs/tws-api/doc/error/codes) even when the socket remains open. On 1100 mark upstream unavailable. On 1101 restore lost subscriptions with pacing. On 1102 verify retained subscriptions without duplicating them. Reconcile in both cases. Prioritise positions, open orders and protection over scanner warm-up.

### Account state and USD/AUD

- Rebuild balances, currency cash, net liquidation, buying power, available funds, positions, orders, executions and commissions. Include external orders and holdings in risk checks without taking ownership. Require complete initial responses and reconcile intervening events against the durable journal. An empty partial response or missing execution history cannot prove Flat.
- Track field age separately from socket health. [Account updates](https://www.interactivebrokers.com/docs/tws-api/doc/accounts/updates) may run on a multi-minute cadence. Retain the 35-second paper reconciliation gate. Verify and document per-field freshness limits before enabling orders. A heartbeat must never refresh a balance timestamp.
- Record **AUD per USD** with source, direction, age and each fill observation. Prefer validated IBKR account conversion rates. If a currency is absent, use a verified, fresh two-sided IBKR AUD.USD quote and invert its midpoint. For example, USD 0.65 per AUD gives approximately AUD 1.53846 per USD. Verify the contract, permissions and age limit in paper before enabling this fallback. Keep conversion separate from cash holdings.
- Missing, stale, non-positive or conflicting FX must block new entries and identify the failed source. Preserve supervision and exits. Never substitute a constant, a prior session's rate or a third-party feed.

### Market data and qualification

Start with SPY as primary benchmark, QQQ as secondary reference, TSLA as the sole entry candidate and GM and F as peers. Recheck contract IDs, listing, currency, sector roles and subscriptions. Only TSLA may generate entries. Reserve capacity for positions and benchmarks first.

Use [streaming quotes](https://www.interactivebrokers.com/docs/tws-api/doc/md/streaming-data) for bid, ask and last, and [five-second TRADES bars](https://www.interactivebrokers.com/docs/tws-api/doc/md/5-second-bars) for regular-session OHLC, volume and weighted price. Count both subscription types and FX against actual capacity. Limit new bar requests to 60 per rolling 600 seconds across restarts and obey stricter broker limits. Reject delayed, frozen, crossed, incomplete or stale quotes. Preserve the two-second entry freshness limit and independent field ages.

Verify volume units against observed data. Aggregate completed bars using volume-weighted prices. Distinguish source time from receipt time. Preserve gaps, halts and corrections. Archive raw events separately from Web API recordings using the existing storage quota and manifest workflow. Drive loss must inhibit entries without blocking supervision.

Include transport, feed types, timestamp policy, volume conversion and aggregation version in the mapping digest. Invalidate prior review and Start authority on migration. Freeze a new future cohort and collect **20 full XNYS sessions** against unadjusted Massive minutes using the [existing qualification rules](feed.md). Retain failed days. Require a current Pass, owner review of the exact digest and ongoing drift checks. No Web API evidence may count toward this cohort.

### Paper orders and recovery

Preserve the [paper lifecycle](paper.md), AUD risk limits, analyst budget and calendar. Only portfolio C can send paper orders. Require deployment enablement, current reviewed mapping, explicit Start, an exclusive writer lease and all existing checks at dispatch. Observation must have no order-writing path.

- Persist intent and broker identifiers before dispatch. Correlate account, client ID, order ID, order reference, permanent ID when assigned and execution IDs. Advance the order sequence safely across restart. Deduplicate fills and late fees. Preserve corrections and unresolved discrepancies.
- Stage the DAY limit buy and attached protective sell stop using [IBKR transmission controls](https://www.interactivebrokers.com/docs/tws-api/order-types/bracket-orders). Keep the existing application-managed target. Prove child activation and protective quantity for partial fills. Treat missing or uncertain coverage as critical. Never infer protection from submission.
- On disconnect between legs, missing acknowledgement or conflicting callbacks, freeze new entries and reconcile before acting. Never blindly resubmit. Alert immediately when exposure cannot be verified. Resume protective management only with confirmed ownership and broker state.
- Stop cancels identified working strategy entries and preserves exit management. Confirmed Flatten must resolve remaining entries and protective cancellations before selling verified residual shares. Never globally cancel or alter unrelated orders. Require broker confirmation before showing Flat.

## 4. Rollout and acceptance

| Gate | Evidence required to proceed |
|---|---|
| 1. Offline adapter | Pin compatible Gateway and Python API versions. Test handshake timeout, duplicate client ID, wrong profile, incomplete snapshots, stale callbacks, USD and AUD base conversions, missing FX, delayed ticks and pacing. Prove live and observation writes are impossible. |
| 2. Paper observation | With writes disabled, compare masked account state and FX to IBKR. Run the recovery targets in §1, including sleep/wake, gateway restart, upstream reset, lost and retained subscriptions, manual disconnect, MFA and phone contention. Verify alerts and absence of duplicate subscriptions. |
| 3. Feed approval | Verify all five lines during regular hours, units, bar boundaries and recording. Publish the new cohort report and owner-reviewed digest. Fail or Inconclusive keeps execution disabled. |
| 4. Supervised paper | Rehearse partial and late fills, duplicate callbacks, uncertain submission, lost protection, Stop during inference, typed Flatten, drive removal and restart with exposure. Inject unsafe faults in fixtures. Verify actual linked orders and closing reconciliation in authorised paper UAT. Record any case still unproven. |
| 5. Default selection | Complete one supervised session and a rollback drill. Attach sanitised incident timings, run IDs, mapping report, order reconciliation and outstanding limitations to the [verification record](verification.md). Obtain owner sign-off before changing the paper default. |

### Cutover and rollback

Use the same procedure in either direction. Stop entries, reconcile and verify Off, zero strategy exposure, no working strategy orders and no unresolved actions. If any are uncertain, stay with the current supervisor and inspect IBKR. Never switch transports mid-position.

Back up the journal and configuration. Disable the writer, revoke its lease, disconnect and log out of the old gateway. Start the selected transport with a new broker epoch in observation mode. Verify identity, balances, FX, orders, executions and feed health. Preserve historical records and prevent old commands from crossing epochs. Reapply the selected transport's own qualification and approval gates before a fresh Start. No automatic fallback or simultaneous writers.

Before handover, update the [gateway guide](ibkr.md), [operations guide](operations.md), feed and paper runbooks with setup, secure access, restart timing, login recovery, incident drills and reversal steps.

## 5. Decisions before activation

- **Before observation** — Confirm the always-awake host, operator access for reauthentication, alert destination and whether simultaneous phone quotes justify separate subscription fees.
- **Before freezing the mapping** — Record tested API versions, account field cadence, FX source and freshness policy, volume units, line budget, data-use rights and first eligible session.
- **Before paper writes** — Review the new evidence, approve the exact mapping and confirm the operator will supervise the first run. Only then may the operator turn off Read-Only API on the dedicated paper gateway, enable the paper deployment and reconnect for fresh checks. Keep live observation read-only. Hosted deployment and live execution retain their separate approval gates.
