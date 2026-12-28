# Massive history UAT

Confirm that your existing subscription permits the requested historical US stock bars, local retention and private export. For paper UAT use the `Massive` item and field `massive_key` in the configured 1Password vault. Live observation uses `Arcturus Trader Live Providers/massive_key` in its own vault. The worker uses Bearer authentication over TLS to `api.massive.com`. No plan changes, paid quotes or purchase calls are supported.

## S3 storage

Arcturus uses one S3 API for market history, manifests and IBKR recordings. PostgreSQL holds the journal and a rebuildable data index. Confirm that your licence covers storage in the selected location. Use one writer per bucket and profile. Paper keys start with `arcturus/paper/`, live keys with `arcturus/live/`.

### Local development with RustFS

1. Pick an existing, dedicated directory on a persistent disk. Give RustFS (UID and GID 10001) write access. Check the drive is mounted and shared with Docker Desktop if applicable. Keep this directory outside the repository. RustFS owns the on-disk format.
2. Keep the [vault bootstrap settings](../README.md#quick-start-on-the-docker-host) for the application's other secrets. In the private, owner-only `.env`, set `RUSTFS_DATA_PATH` to the absolute directory path, and set `S3_ACCESS_KEY` and `S3_SECRET` to unique values. Generate each with `openssl rand -hex 16` and `openssl rand -hex 32` respectively. Keep the same pair across restarts. Use dedicated development credentials. Optionally set `S3_BUCKET` (default `arcturus-paper`).
3. Run these commands at the repository root. To include the gateway, append `-f compose.override.yaml` after the local file on each command.

```sh
docker compose -f compose.yaml -f compose.local.yaml config -q
docker compose -f compose.yaml -f compose.local.yaml up -d --build
```

The [local overlay](../compose.local.yaml) starts RustFS privately at `http://rustfs:9000` and initializes the bucket if missing. Only RustFS mounts the directory. The application accesses objects through S3. No RustFS host ports are published. Compose supplies the local keys as secrets. For shorter commands on Linux and macOS set `COMPOSE_FILE=compose.yaml:compose.local.yaml` in `.env`, adding your gateway override when needed. The local project uses its own PostgreSQL volume. Use the same Compose files to stop and restart it.

### Hosted S3 or Cloudflare R2

Use an existing private bucket. In the selected 1Password vault, create an item named `S3` or set `S3_ITEM` to another item title. Configure these fields.

| Field | Value |
| --- | --- |
| `endpoint` | HTTPS S3 API endpoint, for example `https://s3.ap-southeast-2.amazonaws.com` |
| `bucket` | Bucket name |
| `access_key` | S3 access key ID |
| `secret` | S3 secret access key |
| `region` | Optional signing region, defaults to `us-east-1`. The environment setting `S3_REGION` takes precedence. |

Use a scoped key with bucket health and listing permissions and object read and write access. Require S3 Signature V4, path-style requests and conditional creation with `If-None-Match: *`. Use a dedicated live vault and bucket for live observation. Start with `docker compose up -d --build` using the base file and any required gateway override.

For the existing R2 setup set `S3_ITEM=Cloudflare` and `S3_REGION=auto` in `.env`. Remove `compose.r2.yaml` from your Compose file list and remove `R2_STORE_ID`. Bootstrap accepts the existing `s3-api`, `access-key` and `secret-access-key` labels. Keep the same bucket. Existing objects and manifest IDs remain usable. The old marker is ignored and can stay in place.

### Verification and changes

Check **Market Data → Shared storage** for **S3 storage verified**. The worker verifies access to the bucket and indexes its manifests. The web service can request only historical range manifests and partitions through a private read-only worker socket. It receives no bucket credentials. Keep the worker running for exports and replay.

For an optional integration check run `docker compose exec -T worker python - < ops/check_storage.py` with the same Compose file selection. The check uses synthetic bars, a unique temporary prefix and no provider calls. It requires delete permission for its own test objects. It checks conflict protection, reuse, indexing and CSV export, then removes those objects.

Changing the endpoint or bucket selects a different dataset and changes the feed mapping. Use separate Compose projects and journals for independent stores. Restart bootstrap and both app services after configuration changes. To bring an old filesystem dataset into S3, copy and verify its data and manifest keys under the correct profile prefix before switching. No automatic migration is performed.

## Check real acquisition

1. With entitlements confirmed, request a liquid stock for two recent completed trading days. Select one-minute bars and a split adjustment policy. Search by company or fund name, or by ticker. Dates are inclusive and strictly before today in New York. A request can cover any period from 10 September 2003.
2. Check that the result records the row count, downloaded sessions and manifest ID. Export the CSV. Compare OHLCV and UTC event times with Massive. Minute bars use regular XNYS hours, including early closes. Daily bars use the provider's whole trading day. From 7 December 2026, Massive documents a daily start at 21:00 ET on the preceding evening. The session column preserves the trading date. Receipt time is recorded separately.
3. Repeat the same request. Verified sessions should be reused with the same range manifest ID. Extend the range and confirm only missing sessions are requested. Switch adjustment policy and verify it produces a separate dataset.
4. Review missing dates. No bar is invented for a period without qualifying trades. A session with zero bars is reported as missing and can be retried. A request with no covered sessions fails. A nonempty session does not establish intraday completeness or qualify a feed for trading.

## Long ranges and the library

The worker splits a long request into windows of up to 28 days, fetches four at a time and publishes the newest first. If Massive excludes a window from your plan, the worker stops asking for older dates and keeps the rest. The request then shows the first available date. A Developer plan covers about 10 years. A failed request keeps its finished sessions, so running it again continues from there.

**Market Data Library** lists one row per ticker, interval and adjustment policy, joined across requests. Periods run from the first to the last trading day with bars. **Gaps** are periods you haven't downloaded. **Missing days** were requested and returned no bars. The CSV covers the whole period. Each row pins a merged manifest under `manifests/massive/ranges/`. PostgreSQL holds an index, which the worker rebuilds from the configured store each time it starts.

The worker refreshes the list of active US tickers daily and stores it in PostgreSQL. The web service searches that copy and never receives the Massive key. Enter a delisted ticker exactly.

Split-adjusted sessions keep the adjustment that applied when they were downloaded. If a stock splits later, newly downloaded days use a different basis from the stored ones. Don't extend an adjusted series across a split. Use unadjusted bars instead.

## Storage and recovery

The database elects a single worker. Within that worker, downloads and recording batches share a reservation lock. The worker lists manifests for long requests and transfers up to 20 sessions in parallel. Each write is conditional and verified by reading it back. The worker tracks stored bytes and reconciles usage every 15 minutes. Usage warns at 350 GB and routine reservations stop at 450 GB of the 500 GB allocation. Monitor the underlying disk separately for RustFS.

Session keys include provider, schema, symbol, bar interval and adjustment policy. Compressed Parquet files under `market-data/massive/` use their SHA-256 digest as the revision. Session manifests publish after verification. A final range manifest under `manifests/massive/ranges/` pins the ordered sessions and missing dates. CSV exports check that manifest and each referenced partition before sending data. Keep exports private.

After a failed request, check bucket access and rerun the range. Already published sessions are reusable. Investigate checksum mismatches and restore verified files from backup before retrying. Interrupted writes may leave unreferenced files that count toward capacity. This release has no automatic deletion, provider correction refresh or second publisher.
