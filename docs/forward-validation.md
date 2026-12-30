# Validate the Mac paper stack after reconnect

Use the existing `arcturus-tws` project from the repository root. The validation
overlay selects a separately built local app for the worker and web. It changes
no settings, mounts or order permissions. The checker never starts services,
writes to the journal, places orders or calls a model.

## Restore the existing deployment

Wait for an idle, flat window outside regular market hours. Check that the
original Arcturus disk is mounted, that its **existing** RustFS directory contains
the registered data, and that the Docker journal volume exists. Stop on a mismatch.
Do not create a new directory or initialise a replacement journal.

```sh
diskutil info /Volumes/Arcturus
ls -ld /Volumes/Arcturus/rustfs-data
docker volume inspect arcturus-tws_journal --format '{{.Name}}'
docker image inspect arcturus-tws-app:forward-validation arcturus-tws-app:local --format '{{.Id}}'
```

On 30 December the staged image was `86ddec5abb61` and the original was
`2e820c4f7d5d`. To rebuild the staged image from this checkout, use
`docker build --target app -t arcturus-tws-app:forward-validation .`.
The local browser test uses the frontend lockfile. On a clean checkout run
`(cd frontend && npm ci && npx playwright install --only-shell chromium)`.

The active paper deployment includes the authorized AI overlay. Book C can send
derived indicators on eligible setups during observation, before broker Start.
The app limits spending to US$2.50 per UTC day and US$30 per UTC month.
Keep the AI overlay after the local settings for startup and app rollback.
The validation overlay only selects the app image.

```sh
paper_files=(-p arcturus-tws -f compose.yaml -f compose.local.yaml -f compose.override.yaml
             -f compose.forward.yaml -f compose.paper-ai.yaml)
docker compose "${paper_files[@]}" -f compose.validation.yaml config -q
docker compose "${paper_files[@]}" ps -a
```

For the **stopped stack** after the drive is back, start the dependencies
including the secret bootstrap with the existing volumes and images.

```sh
docker compose "${paper_files[@]}" -f compose.validation.yaml up -d --no-build
```

If the dependencies are **already running and healthy** and bootstrap has
loaded the worker key, replace only the two app containers during the idle window.
When switching AI on or off, recreate bootstrap with the chosen files first
and verify it has exited successfully before replacing the apps.

```sh
docker compose "${paper_files[@]}" -f compose.validation.yaml up -d --no-deps --no-build worker web
```

[Sign in to the paper Gateway](ibkr.md), let Accounts reconcile, and use Connect
if needed. Keep broker Start off. Wait for the scanner to finish subscribing.

## Run the four checks together

Before the New York open, run the following and repeat after a reconnect.

```sh
.venv/bin/python ops/validate_forward.py --massive
```

The flag runs the specified 29 December replay using authenticated read-only
Massive requests for unadjusted replacement bars. Omit it to read only stored
partitions and flag absent references. Both modes need the local object store.
A nonzero exit means at least one check needs attention. The report prints
per-issue results, including failures, without prices, account IDs or credentials.
Keep detailed output local. The legacy Recovery and Shadow launchers are tied
to older patches. Use only their `--status` modes for comparison. The integrated
checks work independently of those patches.

| Check | Evidence to review |
| --- | --- |
| PRO-141 | One paper worker and advisory lock, matching images and Python sources, read-only Gateway configuration, disabled orders, empty reviewed mapping, schema, earlier rows, FX, store, subscriptions and HTTP health. The browser checks the served UI at 390 and 1440 px with synthetic API responses. Compare real Reports for 25 December (empty) and 29 December, and the Active and Archived scanner lists while signed in. |
| PRO-142 | Record the UTC timestamp, pre-open flag, mapping and eligible count. The count is a conservative first-entry snapshot, independent of later breakouts. Inspect each symbol's role, two-second quote check, five-second volume evidence, peer and history exceptions. Missing observations can flag the whole diagnostic while other symbols remain eligible. Confirm share units and permissions directly in Gateway. |
| PRO-157 | Compare the configured and persisted digest and freeze time. Collection readiness can coexist with an Inconclusive review. Review missing minutes, drift and the next day's completed reference coverage. Repaired data never earn credit. If a session is missed, preserve the evidence and review a future start separately. Never change the cohort to erase gaps. Only a reviewed current Pass can contribute to a separate supervised order approval. |
| PRO-144 | Compare raw and replayed counts per symbol, FX seconds, reference gaps, blocked minute offsets, B entries and potential C reviews. Offset zero is the open. Massive bars are assumed available at minute close for this counterfactual only. Legacy archives lack connection IDs. Each archived fragment requires its own fresh quote sides. The live overlay checks actual receipt time and confirmed IBKR TRADES units. |

The four checks are ordered. A missing deployment or unsafe profile stops the run.
Ordinary eligibility or qualification gaps leave the other diagnostics available.
The replay can flag an isolated gap or incomplete FX without invalidating unrelated
symbols. The report does not approve a trade or establish a model verdict.

## Roll back the app

Check the original local tag still matches the recorded image. In a flat, idle
window omit the validation overlay and recreate only the worker and web. Leave
the Gateway, database and volumes in place. No schema change is needed.

```sh
docker compose "${paper_files[@]}" up -d --no-deps --no-build worker web
docker compose "${paper_files[@]}" ps
```

## Offline evidence from 30 December 2026

The original paper services stopped at 11:08 UTC. The registered storage path
was unavailable. The old worker and web matched the merged source at
`bee651c`. Both status launchers reported unavailable services. A temporary,
network-isolated PostgreSQL 17 copy retained 866 events, two experiment days,
two decisions, two virtual trades and no paper intents or fills. The schema
included `mark_fx` and `floor_override`. Report queries worked on the copy.
The 25 active entries each had exchange and reference metadata, with one
additional archived entry.

The stopped worker settings reproduced mapping
`5c5ccbc246c158e7e80406d1276e9e9e4d72acbed065e19a1ec61da69378857a`.
It was frozen 29 December at 21:01:46 UTC with multiplier 1 for 30 December
through 28 January, 0/20 reviewed. Thirteen symbols had rule sectors and
configured peers. SPY and QQQ were benchmarks. Ten had no rule sector.

The 29 December partial replay through 14:08 ET showed four signals, no B
entries, no eligible C reviews and IBM blocked at offset 5. The later database
snapshot has archive pointers for all 390 minutes across 14 replay symbols.
Of 5,460 possible symbol-minutes, 3,568 were complete, 1,882 incomplete and 10
absent. FX was usable at 23,178 of 23,400 one-second samples.

## Reconnect and full replay at 12:02 UTC

The registered volume mounted and the staged web service passed HTTP health
and both browser widths. Docker Desktop could not bind the original RustFS
directory. The worker remained stopped. A one-off reader used the staged
worker image, the real journal in read-only transactions and an in-memory
copy of the stopped object store. The copy was discarded after verification.

All 13 rule candidates and SPY had at least 13 usable same-time samples
throughout the entry window. The 29 December partition was missing for
all 25 contracts. QQQ and the ten observation-only symbols had no minute
partitions in the preceding 20 sessions. IBM had five earlier incomplete
sessions and GM two. No coverage was backfilled during this check.

The 29 December replay verified recordings across 390/390 minutes. With
unadjusted Massive bars it covered 5,457 of 5,460 symbol-minutes. IBM still
lacked usable bars at 09:35, 12:57 and 14:02 ET. Of 1,158 FX observations,
1,145 were usable after counting only the last pre-open rate at the bell.
The same four signals failed deterministic filters as in the partial review.
No B entry or eligible C review occurred. The journal retained 866 events,
two decisions and two virtual trades. This replay earns no qualification credit.

## Restored deployment at 12:09 UTC

Restarting Docker Desktop restored access to the original RustFS directory.
While the worker was stopped, the history downloader held the worker advisory
lock and added 234 missing partitions. It verified and reused 266. All 500
symbol-days for 1–29 December are now present. Of those, 27 contain gaps
across GM (2), IBM (6), TEAM (17), BA (1) and CAT (1). The minimum across all
entry boundaries was 13 samples for the weakest rule candidate, IBM. TEAM
remains observation-only.

The worker and web match the staged sources. The single worker lock, original
store, schema, journal, report queries, HTTP health and browser checks passed.
Both Shadow status checks passed. The legacy Recovery patch check rejected
the newer source. The integrated checks verified recovery directly. Replaying
stored data in the running worker reproduced the full-session results above.
Gateway was reconnecting at the time of the check. A live FX and subscription
check still requires authenticated paper observation. The frozen plan remains
unchanged at 0 of 20 reviewed sessions.

## Authenticated paper checks on 30 December 2026

At 12:14:33–35 UTC both worker and web passed all seven checks, including
one worker lock, storage, broker FX and 25/25 type 1 subscriptions. Both
matched the frozen mapping above. The real journal and empty-day report
queries passed. Chromium checked served assets with synthetic API responses.
The old Recovery launcher still expects an earlier patch fingerprint.

From 07:14:59 to 07:15:59 ET, all 61 samples had fresh AUD per USD via
the simulation-only inverted AUD/USD midpoint. The maximum simultaneous
eligible count was **0 of 13**. SPY never met all freshness checks. Only
NVDA (twice), QQQ and TQQQ (once each) did. GM, F and IBM lacked bid, ask
and last throughout. AAPL and META lacked ask and last. Each symbol showed
a volume timestamp, often stale. Require fresh inputs again on each scan.
Keep incomplete observations blocked and the original mapping intact.

| Rule role | Symbols | Reason |
| --- | --- | --- |
| Automotive | TSLA, GM, F | Same-sector peers |
| Semiconductors | NVDA, AVGO, AMD | Same-sector peers |
| Computers | IBM, AAPL | Same-sector peers |
| Communication Services | SPCX, GOOGL, META | Same-sector peers |
| Software | ANT, MSFT | Same-sector peers |
| Benchmarks | SPY, QQQ | SPY required for context, both excluded from entries |
| Observation only | TEAM, JPM, LLY, TQQQ, XOM, WMT, UNH, GLD, BA, CAT | No rule sector |

The first missing minute in each incomplete December history is below.
Times are ET. Only the continuous prefix contributes to same-time samples.

| Symbol | December day and first gap |
| --- | --- |
| BA | 08 14:49 |
| GM | 04 13:43, 09 12:53 |
| CAT | 29 11:34 |
| IBM | 01 12:35, 18 13:40, 21 12:09, 23 12:45, 28 11:17, 29 09:35 |
| TEAM | 01 12:57, 02 12:19, 03 12:25, 04 12:02, 07 12:26, 08 10:48, 09 09:33, 11 09:34, 15 10:49, 16 13:09, 17 11:20, 21 11:38, 22 09:52, 23 09:57, 24 09:59, 28 09:59, 29 09:43 |

For each contract, the change between the first and last positive type 1
cumulative volume observations in the verified 29 December archive was
0.955–1.067 times the available regular-session reference volume. GM was
0.997 and TEAM 1.014. This supports share units at 1×. Partial references
and differences at the session boundaries limit the comparison to scale.

At 12:14:51 UTC the collection check passed with 25 real-time contracts.
The 30 December–28 January review was Inconclusive at 0/20 before the
first open. No replay or replacement bars count toward that review.
The combined command still exits nonzero for the premarket and reference
gaps described above. Paper execution, AI calls and alerts were disabled
during those checks.

## Paper AI activation on 30 December 2026

Before the open, the paper AI bootstrap loaded the worker credential and
the worker and web were recreated with the AI overlay. Both reported
`gpt-5.4-mini-2026-03-17` configured with budget available. The OpenAI model
lookup returned HTTP 200. No synthetic inference was requested. The first
eligible Book C setup will exercise the verdict path. Broker execution and
alerts remain disabled.

## PRO-143 · IBM on 29 December 2026

**Finding.** The stream recorded quotes and cumulative volume. Neither volume
increase had a recent trade price, so the worker could not form a priced bar.
IBKR historical TRADES reported zero trades and zero volume for that minute.
Massive omitted the interval. This leaves no usable replacement. The
observations do not establish why the cumulative counter moved or prove a
vendor outage. Keep the gap.

The original plan used IBM stock, NYSE, USD, SMART routing, conid 8314.
The current watchlist, archived contracts and fresh IBKR contract lookup
agree. The regular XNYS session ran from 14:30 to 21:00 UTC. The sixth minute
was [14:35, 14:36) UTC, equivalent to [09:35, 09:36) EST. All three archive
fragments below passed manifest, mapping and payload checks. All events were
type 1 and arrived within their minute. No stream incident was logged from
the open through 09:38 ET.

| ET | TWS events | Last updates | Positive volume deltas | Journal minute | Fresh IBKR TRADES | Unadjusted Massive |
| --- | ---: | ---: | ---: | --- | --- | --- |
| 09:34 | 45 | 13 | 15 | Incomplete | Valid | Valid |
| 09:35 | 20 | 0 | 2 | Absent | Flat, zero trades and volume | Absent |
| 09:36 | 83 | 15 | 18 | Incomplete | Valid | Valid |

The previous last arrived on the 09:34:51.892235 ET tick. The 09:35 volume
ticks at 12.148876 and 42.266162 seconds were 20.256641 and 50.373927 seconds
later. Both exceeded the five-second limit. Reprocessing identified stale last
and tick gaps in all three minutes, plus an end gap at 09:35. Original fault
fields were null. The 09:35 fragment includes seven bid and five ask updates.
Neither side can stand in for a trade. No IBM repair was stored for this day.

The original plan used multiplier 1 with confirmation unset. The archived
cumulative change was 1.067 times available Massive share volume for IBM.
Nine complete minutes independently matched IBKR historical units at 1×.
The zero-volume result does not depend on the factor.

**Evidence checked on 30 December, UTC**

* Original mapping `556ecf411e65ccd4d1582c664d3a1782ab4fe3f07d9dc269faaf03a4013202d4`.
  The verified 09:35 Parquet digest was
  `a5c37f1e06a93b25429b940c73b2a3910fb5e2ecd23e9e5191679e2d50e722a9`.
* At 12:31:31 the fresh unadjusted Massive response omitted 09:35 even
  before local filtering. All 387 regular-session bars matched the saved
  OHLC, volume, VWAP and timestamps. Partition SHA-256
  `fb1c9742fbaaa118f3441bcacf83474c751f1e6ffbfffe4cb731c5fca3fc72c9`.
* At 12:34:05.162441 the one-off paper Gateway request returned 390 one-minute
  regular-session TRADES rows, 387 usable. The three adjacent observations
  are held separately in the Git-ignored local file
  `data/pro143/ibm-20261229-trades.4XTX3z.json`, SHA-256
  `30843d4db8ce535ed295fe5605972c1411cf8d453161ef795b78b79cba8a4def`.
  No backdating or insertion into the repair table.

**Decision impact.** The gap breaks IBM's opening range before the first
09:50 check. AAPL loses its sole Computers peer. Neither symbol produced a
recorded opportunity or replay trigger. The only journal opportunities were
ANT B and C. The mixed-source replay rejected SPCX, META, ANT and GM on
other filters, with no B entries or eligible C reviews. No trade, executable
quote, verdict or qualification credit was created by this investigation.

The scanner now names the missing minute and affected peer. The regression
also checks that an unrelated sector with a flat peer can continue.
The deployed app image is `378358dd9ae2`. For an immediate rollback, verify
`arcturus-tws-app:pre-pro143` is `86ddec5abb61`, retag it as
`arcturus-tws-app:forward-validation` and recreate only the worker and web
with the same overlays in a flat, idle window.
