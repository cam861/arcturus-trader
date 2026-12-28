# From account observation to supervised paper UAT

The existing paper login can remain in use. The next milestone is a verified live **market data** stream. Account access alone cannot establish quote entitlement, stream accuracy or permission to transmit derived data to a model. Paper execution and paid inference are separate opt-ins. Production remains observation-only.

## Start with the scanner

1. Pull the latest `codex/observation-uat` branch. Preserve the existing gateway and certificate pin in `compose.override.yaml`. Check [IBKR](ibkr.md) and [storage](history.md) before proceeding. For local RustFS, include `-f compose.local.yaml` after `-f compose.yaml` in the commands below.
2. Copy the [paper settings](../compose.research.yaml) once. The local copy is ignored by Git. Keep the two vault bootstrap settings in the normal environment file.

   ```sh
   cp -n compose.research.yaml compose.local-research.yaml
   ```

3. Verify each contract and sector, the benchmark and your streaming and retention entitlements. The three included contracts demonstrate a small watchlist. Adjust it before freezing the evaluation. Leave the AI, alert and order switches disabled. For an initial connectivity check, leave the date and volume units unset.
4. Use these three files for observation. The [paper AI instructions](#gpt-54-mini-for-paper-uat) add a fourth file for paid reviews. The following shell function keeps the existing local gateway configuration.

   ```sh
   arcturus_paper() {
     docker compose -f compose.yaml -f compose.override.yaml -f compose.local-research.yaml "$@"
   }
   arcturus_paper config -q
   arcturus_paper up -d --build
   arcturus_paper ps -a
   ```

5. Sign in at the gateway and connect from **Accounts** in the [paper console](http://127.0.0.1:8080). Check the masked account and broker balances. Open **Scanner** during regular trading hours. Confirm real-time bid, ask, last, age and the advancing chart against IBKR. Check the IBKR USD/AUD rate. Missing FX cannot be replaced by an assumed rate.
6. Follow the [feed review](feed.md). Verify IBKR volume units and add the explicit multiplier. Choose a future first date in `FEED_START` and recreate the services **before the open**. Record the digest and frozen dates. Download unadjusted minute history for the preceding 20 sessions and then each completed observation session for every symbol, including the benchmark. Keep recording and reviewing subsequent sessions. Download the full JSON from Scanner to review gaps and signal differences. Changing the mapping requires a new window.

**A live connection does not authorise an order.** The test requires 20 full sessions. Missing evidence, an expired review or an inconclusive comparison blocks paper activation. There is no bypass. The sampled IBKR feed may fail these thresholds.

## Inspect a decision

The scanner uses the exchange calendar and the first 15 regular minutes. The first completed five-minute close above the opening high can trigger once per symbol per session from 09:50 New York time. The signal expires in 45 seconds. Missing, delayed or stale prices cannot produce a fill. Start is independent of observation and research.

| Book | Rule |
|---|---|
| A | Mechanical breakout with common market, FX and risk checks |
| B | A with at least five prior same-time samples, relative volume of at least 1, spread up to 15 basis points, and nonnegative VWAP distance, benchmark and sector peer moves |
| C | B with a valid AI acceptance. Only C can separately reserve an IBKR paper entry |
| D | B with independent AI review using candidate rank and virtual D exposure. The target may be reduced from 2R to 1R, where R is entry minus stop |

Each simulator uses the first eligible observed quote after evaluation, buys at the ask and sells at the bid. Quantities are whole shares. The opening low defines the stop. A US$2 round-trip fee and the [paper risk assumptions](paper.md) apply. Modelled results omit queue position, partial liquidity and actual routing latency. Rejected opportunities with sufficient inputs are followed separately. Missing inputs can prevent any hypothetical outcome.

In **Decisions**, inspect the timeline or graph, evidence dates and digests, risk result, model rationale and any broker events. A virtual result can differ from paper dispatch. **Stop entries** inhibits paper reservations and begins cancellation of identified working strategy buys. It leaves research running, including paid reviews if enabled. To suspend paid calls, disable AI and recreate the stack after resolving any paper exposure.

## GPT-5.4 mini for paper UAT

The [paper AI overlay](../compose.paper-ai.yaml) selects `gpt-5.4-mini-2026-03-17`. Books C and D share **US$0.25 per UTC day and US$3 per UTC calendar month** in this deployment. The app uses the [standard OpenAI prices](https://developers.openai.com/api/docs/models/gpt-5.4-mini) of US$0.75 per million uncached input tokens, US$0.075 per million cached input tokens and US$4.50 per million output tokens. Check the rate card when pricing changes. These app limits exclude other uses of the OpenAI project.

The overlay enables paid inference and records permission to share derived indicators for this paper UAT. **Paid calls can begin during observation, before Start.** The request contains a random ID, expiry, book, numeric context and instructions. D also includes rank, count and open risk. It omits account IDs and raw bars. Each review uses a strict JSON schema, no tools and a 512-token completion limit.

On the paper host, keep the existing gateway, storage and watchlist files from the scanner setup. Confirm `Arcturus Trader Paper AI/openai_key` is populated in 1Password. The bootstrap reads the key with the OP CLI and mounts it only for the worker. Apply the AI file last so it takes precedence over the disabled values in earlier copies of the research template. Change settings between sessions with no unresolved paper exposure.

```sh
arcturus_paper_ai() {
  docker compose -f compose.yaml -f compose.override.yaml -f compose.local-research.yaml -f compose.paper-ai.yaml "$@"
}
arcturus_paper_ai config -q
arcturus_paper_ai up -d --build bootstrap worker web
```

Check **AI usage** for the pinned model, both limits and configured status. Reconnect the paper account after the worker restarts. Use `arcturus_paper_ai` for subsequent commands to keep reviews enabled. To return to observation without paid calls, run `arcturus_paper up -d bootstrap worker web` with the AI switch disabled in the local research file. Keep the journal volume intact.

The ledger reserves a conservative request cost under a transaction lock. The journal warns when reservations cross 80%. Unknown usage holds its reservation. Compare the usage CSV against provider invoices. Unsettled usage prevents a definitive cost result. There is no silent model fallback or automatic retry of interrupted calls.

For optional incident delivery put the HTTPS receiver URL in `Arcturus Trader Paper AI/alert_webhook` and set `ALERTS_ENABLED` to `enabled` in the local research settings. The receiver gets the event ID, profile, action and time. Check delivery under supervision. Failures appear in the journal. Delivery has limited retries and suppression of repeated events.

## Paper activation and evaluation

After a successful feed review, follow the separate [paper runbook](paper.md). Both the reviewed digest and deployment enablement are required before an authenticated Start. Stay present to verify broker-held protection. A paper session never promotes itself to live.

Use **Reports** to select a period, print and download CSVs. Review the four virtual books separately from broker equity. Compare C minus B and D minus C on matching sessions, including valid no-trade sessions. The interval resamples whole daily differences 1,000 times. A model or settings change creates a different cohort. A period spanning cohorts cannot supply one comparable return. A complete session requires uninterrupted observation and archived complete minutes across the configured watchlist. The review threshold is 60 complete sessions and 200 closed trades per strategy. Passing the sample-size check cannot establish profitability.

The execution CSV includes broker prices, decision and approved asks, simulated entry, fill ratio, delay and commissions. Reconcile cash flows and currency effects against the broker statement. The report flags differences without asserting attribution. In **Market data**, open an unadjusted minute request and download its opening range replay CSV. This compares pinned historical signals to recorded A triggers for that symbol. A missing decision can reflect a watchlist difference or an outage. Intraday bars alone cannot reconstruct historical membership, executable quotes or fills.
