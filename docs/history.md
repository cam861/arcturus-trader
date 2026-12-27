# Massive history UAT

Confirm that your existing subscription permits the requested historical US stock bars, local retention and private export. For paper UAT use the `Massive` item and field `massive_key` in the configured 1Password vault. Live observation uses `Arcturus Trader Live Providers/massive_key` in its own vault. The worker uses Bearer authentication over TLS to `api.massive.com`. No plan changes, paid quotes or purchase calls are supported.

## Register the data directory once

1. Verify the external drive's volume UUID against your host records with `diskutil info /Volumes/Arcturus` on macOS or `lsblk -f` and `findmnt` on Linux. Confirm the intended drive is mounted before creating an empty directory on it. Docker Desktop must have permission to share this directory. The worker runs as UID and GID 10001. On Linux grant that identity read and write access to the dedicated directory only.
2. Generate a separate store UUID with `uuidgen`. Keep the volume identity and store UUID in your host records. The application validates the store marker on every use. Docker bind mounts do not expose the host volume UUID, so repeat the host check after moving or reconnecting the drive.
3. Create a local, Git-ignored `compose.override.yaml` at the repository root. Replace both `STORE_ID` values with the same generated UUID and adjust both source paths. Keep `.env` unchanged.

```yaml
services:
  worker:
    environment:
      STORE_ID: "replace-with-store-uuid"
    volumes:
      - type: bind
        source: /Volumes/Arcturus/ArcturusData
        target: /data
        bind:
          create_host_path: false
  web:
    environment:
      STORE_ID: "replace-with-store-uuid"
    volumes:
      - type: bind
        source: /Volumes/Arcturus/ArcturusData
        target: /data
        read_only: true
        bind:
          create_host_path: false
```

After building the application and configuring 1Password, replace `UUID` below with the generated store UUID. Registration refuses nonempty directories and never creates missing paths.

```sh
docker compose run --rm worker store init /data --store-id UUID
docker compose up -d
```

For an existing registered store, verify its identity and skip registration. Include the override explicitly when specifying Compose files with `-f`. To run without a drive, omit the override using `docker compose -f compose.yaml up -d`. Downloads and exports remain unavailable until the configured drive returns. Never move the marker alone or copy it to a replacement drive.

## Check real acquisition

1. With entitlements confirmed, request a liquid stock for two recent completed trading days. Select one-minute bars and a split adjustment policy. Search by company or fund name, or by ticker. Dates are inclusive and strictly before today in New York. A request can cover any period from 10 September 2003.
2. Check that the result records the row count, downloaded sessions and manifest ID. Export the CSV. Compare OHLCV and UTC event times with Massive. Minute bars use regular XNYS hours, including early closes. Daily bars use the provider's whole trading day. From 7 December 2026, Massive documents a daily start at 21:00 ET on the preceding evening. The session column preserves the trading date. Receipt time is recorded separately.
3. Repeat the same request. Verified sessions should be reused with the same range manifest ID. Extend the range and confirm only missing sessions are requested. Switch adjustment policy and verify it produces a separate dataset.
4. Review missing dates. No bar is invented for a period without qualifying trades. A session with zero bars is reported as missing and can be retried. A request with no covered sessions fails. A nonempty session does not establish intraday completeness or qualify a feed for trading.

## Long ranges and the library

The worker splits a long request into windows of up to 28 days, fetches four at a time and publishes the newest first. If Massive excludes a window from your plan, the worker stops asking for older dates and keeps the rest. The request then shows the first available date. A Developer plan covers about 10 years. A failed request keeps its finished sessions, so running it again continues from there.

**Market Data Library** lists one row per ticker, interval and adjustment policy, joined across requests. Periods run from the first to the last trading day with bars. **Gaps** are periods you haven't downloaded. **Missing days** were requested and returned no bars. The CSV covers the whole period. Each row pins a merged manifest under `manifests/massive/ranges/`. PostgreSQL holds an index, which the worker rebuilds from the drive each time it starts.

The worker refreshes the list of active US tickers daily and stores it in PostgreSQL. The web service searches that copy and never receives the Massive key. Enter a delisted ticker exactly.

Split-adjusted sessions keep the adjustment that applied when they were downloaded. If a stock splits later, newly downloaded days use a different basis from the stored ones. Don't extend an adjusted series across a split. Use unadjusted bars instead.

## Storage and recovery

The worker takes an exclusive advisory lock on the marker to check capacity for the whole request, then again for each batch of up to 20 sessions. It never holds the lock while contacting Massive, so the live recorder can keep writing. Keep other writers off this directory unless they use the same protocol. The current worker serializes acquisitions, with no automatic cleanup or research project migration. Shared capacity includes staged files and other files in the registered tree. Usage warns at 350 GB, routine reservations stop at 450 GB of the 500 GB allocation, and the filesystem must retain 20 GB free. Use a filesystem that supports advisory locking, hard links and directory sync.

Session keys include provider, schema, symbol, bar interval and adjustment policy. Compressed Parquet files under `market-data/massive/` use their SHA-256 digest as the revision. Session manifests publish after verification. A final range manifest under `manifests/massive/ranges/` pins the ordered sessions and missing dates. CSV exports check that manifest and each referenced partition before sending data. Keep exports private.

After a failed request, verify the volume and rerun the range. Already published sessions are reusable. Investigate checksum mismatches and restore verified files from backup before retrying. Interrupted writes may leave unreferenced files that count toward capacity. This release has no automatic deletion, provider correction refresh or second publisher.
