# Supervised IBKR paper execution

The standard deployment observes accounts. This optional mode sends **real requests to the IBKR paper environment** for portfolio C only. A live deployment cannot use the paper writer. The worker has no API for submitting arbitrary orders or accepting an IBKR warning. Use a dedicated individual paper account and keep an operator at the gateway during UAT.

## Before Start

1. Follow [IBKR setup](ibkr.md) and sign into a paper session. Check the exact account in 1Password, the masked suffix in Arcturus and the selected account in IBKR. Do not manually trade strategy symbols during a run. Keep the live deployment separate.
2. Verify US equity permissions and entitlements, the symbol-to-contract mapping, sector classifications, volume units, historical store and the IBKR USD/AUD rate. Document the results of the 20-session compatibility review. Require a current **Pass** for the frozen mapping. Review the model, spend limits, notification delivery and loss assumptions.
3. Only after owner approval, configure the **paper** web and worker environments in the local Compose override. Set `PAPER_REVIEWED_MAPPING` to the approved mapping digest, set `PAPER_EXECUTION` to `enabled`, and use the same feed, benchmark, `SECTORS` and analyst settings in both services. Keep credentials in 1Password. Recreate the services and reconnect. No switch overrides missing qualification or session evidence.
4. Inspect the current snapshot, working orders and readiness list. **Start paper** authorises the current account, broker epoch, reviewed mapping and exchange date. Only a new eligible signal with an accepted C decision can produce an entry. No signal is a valid result.

## Limits and order lifecycle

The versioned `aud-v1` policy in [risk.py](../trader/risk.py) assumes an A$5,000 allocation capped by marked strategy equity and broker net liquidation. The first Start on a trading day captures opening allocated equity. The first such opening in the week sets the weekly reference. Planned loss per entry is 0.25%. Daily and weekly limits are 1% and 3%. Realised losses net of fees consume the limits. Gains do not restore spent allowance. Pending orders and open exposure share a risk reservation. Marked equity floors also inhibit entries.

Sizing uses whole shares, a maximum of three symbols, 1× gross exposure, a 40% sector cap, available funds and buying power. External holdings count toward concentration. Unknown sectors or unattributed working orders block a new entry. US$2 round-trip fees and 10 bps slippage below the stop are **planning assumptions**. Validate these against the paper account. Gap risk, exchange halts, data loss and fees can produce larger losses. The paper worker uses the IBKR ledger first. If an AUD or USD account lacks a rate for the other currency, it requests [AUD per USD from IBKR](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/contract/currency-exchange-rate) during that observation. Missing FX blocks new entries. FX is recorded at fill observation. Execution-time FX may differ.

| Event | Worker action |
|---|---|
| Eligible entry | Reserve risk and a unique intent in PostgreSQL. Recheck the worker lease, session, account, signal expiry, reviewed mapping, capacity, contract, quote age under two seconds and spread before dispatch. Send a regular-hours DAY limit Buy with a linked broker stop Sell. |
| Stop entries | Inhibit reservations, void unsent entries and request cancellation of identified working strategy Buys. Continue supervising existing fills, targets, protection and exits. A submitted order may still fill. |
| Partial or late fill | Match by durable client reference or verified broker ID. Compare holdings, cumulative fills, execution IDs and protective quantity. A gap stops entries and initiates a controlled unwind when ownership is clear. |
| Target or confirmed Flatten | A fresh bid at the target, or an exact typed confirmation naming the masked account and quantities, initiates the exit sequence. Cancel remaining entry quantity, wait for confirmation, then cancel the identified protective stop. Only after both legs are terminal can the worker sell the confirmed residual shares at market. |
| Session close | Inhibit entries 30 minutes before the NYSE close, request exits at 10 minutes and escalate unresolved exposure at five minutes. The calendar includes early closes. |
| Worker restart or session loss | Stop entries, preserve order history and reconcile unresolved intents. An explicit Start is required after recovery. Never change the configured account or disable the worker while exposure remains. |

## Failure handling and UAT evidence

**If a cancellation, protective order, fill or position is unclear, inspect IBKR immediately.** The worker polls during exposure. Broker updates can lag, and stop cancellation before a controlled exit leaves a period without broker protection. Acknowledgement alone does not establish a fill or a flat account. The worker will not infer zero holdings from a failed read.

The journal records an action before transmission. If the connection drops, the process exits around dispatch, or IBKR asks for confirmation, the action can remain unresolved. The worker does not blindly repeat an ambiguous request or automatically accept a warning. Check broker orders and executions before intervening. Reconcile after restoring the session. Missing references, absent child reports, changed execution details or unverified ownership can require manual investigation. Do not erase the journal or force an unresolved intent closed.

Automated tests cover local safety policies. Acceptance still requires observed evidence from an authorised paper session. Record the mapping and run IDs, sanitized operator events, order and execution references, and closing reconciliation. Verify actual bracket acceptance and child activation, Stop during inference, partial fills, late fills, unknown acknowledgement, duplicate execution delivery, restart, loss of storage and session recovery. Test Flatten only against a verified strategy holding. Confirm the broker shows neither residual strategy inventory nor working strategy orders. Keep the deployment supervised until those checks pass.
