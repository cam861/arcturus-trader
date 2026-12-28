# IBKR streaming and qualification

The TWS API provides **sampled market updates**. This implementation records the stream for observation and measures whether it agrees with the unadjusted Massive minute history used by the scanner. A broker login, market data rights and completed evidence are still required. Starting the feed never submits an order.

## Manage the watchlist

Open **Scanner → Add symbol**. Search by company name or exact ticker, select the result and choose **Add to watchlist**. The worker waits for a verified IBKR connection, requests contract details for the exact ticker on SMART in USD, then subscribes on the same TWS socket. Only a unique stock or ETF match is accepted. Pacing and market data permissions apply. A failed lookup can be retried or removed. New symbols without a configured sector are for observation only.

Select a symbol and choose **Archive** to stop its subscription. The worker calls `cancelMktData`, saves the partial minute when available and keeps other subscriptions open. After an interruption, it checks subscriptions retained by Gateway against the latest list, including an empty list. Under **Archived**, select a symbol and a New York date to inspect past bars. **Restore** resumes observation without filling the gap. No container restart is needed. Watchlist edits are locked during a paper run or while strategy exposure remains.

PostgreSQL stores watchlist membership and minute bars. The worker writes sampled updates to Parquet in S3 or local RustFS. Chart history and coverage span compatible TWS revisions for the same contract, account, profile, storage location and units. The [Gateway migration](IB-Gateway-Migration-PRD.md) starts a separate history from the Web API recordings. Each active list change creates a separate feed plan for qualification and strategy checks. A change during a frozen experiment interrupts that evaluation. The chart can show earlier bars that are ineligible for the new plan.

## Before collecting evidence

1. Confirm streaming subscriptions, paper sharing, private recording and analysis rights. Complete the [gateway setup](ibkr.md) and [S3 setup](history.md). Disable execution during observation. Keep the operator's computer awake and its clock synchronized.
2. Select a stable US equity universe with a benchmark, multiple listing networks, active opens and at least two stocks per sector used in peer comparisons. Verify each contract ID, ticker, asset class, currency and units with IBKR. The worker only supports exact ticker matches. Omit instruments requiring a mapping it cannot verify.
3. Add non-secret settings to the worker's environment in the local Compose override. Keep the vault bootstrap file unchanged. The example shows the syntax. Replace the contracts and date with the verified universe and a future start date.

```yaml
services:
  worker:
    environment:
      FEED_CONIDS: "SPY:756733,AAPL:265598,MSFT:272093"
      FEED_START: "2027-01-04"
      FEED_VOLUME_MULTIPLIER: "1"
      BENCHMARK: "SPY"
      SECTORS: "SPY:Benchmark,AAPL:Technology,MSFT:Technology"
```

| Setting | Effect |
|---|---|
| `FEED_CONIDS` | Initial symbol and contract pairs for an empty watchlist. After import, use the scanner to manage the list. Archived entries stay archived on restart. Up to 85 active symbols, with unique tickers and contract IDs. |
| `FEED_START` | First date eligible for the frozen 20 full XNYS sessions. Empty permits observation without qualification. The mapping must exist in the journal before the first open. |
| `FEED_VOLUME_MULTIPLIER` | Set to 1 for cumulative shares or 100 for confirmed 100-share lots in TWS cumulative volume. Omission leaves the units unconfirmed and blocks qualification. |
| `BENCHMARK` | Primary market benchmark, default SPY. Include this symbol in the contracts. |
| `SECTORS` | Symbol-to-sector assignments used by the scanner. The benchmark uses the reserved label Benchmark. |

Changing the contract set or order, benchmark, sectors, account, profile, store, strategy, mapping, thresholds, units or dates changes the mapping digest. A new mapping needs its own future evidence window. Select a new start date when invalidating a completed cohort.

4. Start the worker, sign in to the local gateway and connect from Accounts **before** the regular session. If the scheduled start has already passed, choose a new future window and preserve the previous results. The worker requires the authenticated, allowlisted and reconciled broker state. The worker shares the verified TWS session.
5. Verify each line on the scanner. The worker subscribes via `reqMktData` after checking each contract. It tracks entitlement, last trade, bid, ask and cumulative volume. It prioritizes configured holdings and orders, then benchmarks. It reserves up to 60 new requests in a rolling 600-second period even after restart. Large lists or repeated reconnects require additional lead time. Respect the actual account's available lines and include external TWS usage in capacity planning.

## Interpretation

- TWS market data type 1 must confirm real-time data. Delayed, frozen, incomplete, missing and wrong-symbol updates cannot supply an eligible quote. Bid, ask and last each have an independent clock. The oldest timestamp determines quote age. The dashboard marks data stale after five seconds. The strategy requires a two-sided quote at most two seconds old.
- The worker timestamps each socket update on receipt in UTC. These timestamps cannot establish exchange trade time. Only regular-session updates form bars. Early closes and daylight saving use the XNYS calendar. Gaps longer than five seconds, incomplete volume and resets invalidate affected minutes. A missing minute is never filled with an invented price.
- OHLC and VWAP are estimates from sampled trades. The worker weights each last price by the observed increase in cumulative volume. Aggregating these values is a proxy for true trade VWAP. It can miss trades, redistribute volume between minute boundaries or differ from consolidated history. The mapping must pass measured comparisons before consideration for paper use.
- PostgreSQL stores normalized closed minutes for the scanner. A separate bounded queue writes allowlisted raw events as compressed immutable Parquet under `market-data/ibkr/tws/`. The publisher reserves S3 capacity with the same exclusive lock used for history downloads. It publishes `manifests/ibkr/` last and records the digest in PostgreSQL. An unavailable bucket or saturated queue leaves an evidence gap. On a detected disconnect the worker saves the current partial minute as incomplete. If it reconnects in the same minute, it archives the new fragment separately and leaves the original bar incomplete. A process crash can still lose buffered updates. Reconnecting never backfills the original recording from historical bars.

## Compare and review

Download **unadjusted one-minute** Massive history for the configured symbols for the preceding 20 sessions and then for each completed observation day. Prior-session relative volume uses only uninterrupted prefixes ending at the same regular-session minute. The scanner records the dates and reference digests. History downloads accept dates strictly before today in New York.

The background review runs every ten minutes independently of HTTP, broker and order processing. The scanner returns the last 40 symbol-days. While signed in, open [the complete JSON report](http://127.0.0.1:8080/api/feed/report) on the paper host. The report includes the mapping, frozen calendar, thresholds, observed and reference counts, per-day comparisons, signed outliers and divergent signal timestamps. Failures and missing dates remain in the cohort. Review half-days, halts and daylight-saving transitions separately.

The 95th percentile uses nearest rank. Absolute minute close and cumulative VWAP errors must be at most 2 and 5 basis points respectively. The 95th percentile of absolute session volume error must be at most 5%. Missing expected bars must be below 0.1%. Both feeds run the same opening-range breakout rule. Signal agreement must be at least 98% of the union of triggered keys, with no credit for mutual inactivity. Missing evidence, no triggered signals, unresolved differences or invalid denominators prevent a Pass. Each subsequent full day is checked for drift. The earliest unresolved divergence blocks requalification.

Paired diagnostics use one share at the next minute open, session-end exit and one basis point per side. Common fills use Massive prices for both signal sets. The observed sensitivity uses IBKR prices. These are diagnostic comparisons only. They omit commissions, actual fills, strategy sizing, model calls and broker queue position. Review all material differences and the separate portfolio reports before authorizing paper operation. Exact tick tape, depth strategies, paid Databento comparisons and automated correction of missing evidence are outside this mapping.

A Pass applies to this measured mapping only. Paper execution separately requires explicit deployment settings including `PAPER_REVIEWED_MAPPING` equal to the reviewed digest, a valid account and risk checks, and an operator start. Never reuse the paper decision for production.
