# Arcturus Trader

Single-owner console for IBKR Web API observation, Massive history and **supervised paper UAT**. The default deployment observes the configured account and downloads requested history. The optional research configuration adds live scanning, decision review, four independent virtual books and performance reporting.

**Already connected to the paper gateway?** Follow [the scanner and evaluation guide](docs/operations.md) to add a watchlist without replacing your local gateway or storage settings. Complete [feed qualification](docs/feed.md) before considering [paper execution](docs/paper.md). Production supports observation only. Paid inference, alerts and paper orders are disabled by default. The [GPT-5.4 mini paper overlay](docs/operations.md#gpt-54-mini-for-paper-uat) enables paid reviews with shared US$0.25 daily and US$3 monthly limits.

See the [development plan](docs/development-plan.md) and [PRD v0.4](docs/Arcturus-Trader-PRD.md). The operator console uses real observations. No market fixtures are required.

## Quick start on the Docker host

Use Docker with Compose v2.24.4 or newer. The default project is paper. Only the bootstrap container receives the 1Password token. The official OP CLI is included in its image.

1. Use a dedicated paper vault. Supply `OP_SERVICE_ACCOUNT_TOKEN` and `OP_VAULT` via your shell or an owner-only local `.env` based on [.env.example](.env.example). Do not paste secrets into chat, commit them or print the rendered Compose configuration.

   ```sh
   cp -n .env.example .env
   chmod 600 .env
   ```

2. Fill in the two settings. With a service account that can create items, run the following once. Existing titles are skipped. The command never prints secret values.

   ```sh
   docker compose build bootstrap
   docker compose run --rm --no-deps bootstrap provision
   ```

   | Paper vault item | Fields |
   |---|---|
   | Arcturus Trader Paper Owner | Generated console `password` and Argon2id `owner_hash`. Keep the pair in sync. |
   | Arcturus Trader Paper Service | Generated `db_password` and `session_key`. Changing the vault field alone cannot rotate an existing PostgreSQL password. |
   | IBKR | Set `ibkr_account` to the exact paper account ID, including its DU or DUR prefix. |
   | Massive | Set `massive_key` to the API key for historical stock bars. |
   | Arcturus Trader Paper AI | Optional `openai_key` and `alert_webhook`, read only when their respective switches are enabled. |

   Provisioning preserves existing items. Bootstrap reads `IBKR/ibkr_account` and `Massive/massive_key` directly from the selected vault. If you used the earlier combined Paper Providers item, move its values into those two fields before upgrading. A new installation can leave either field set to `UNSET` to disable that integration. A missing item or unreadable field stops bootstrap.

   Check access before starting the stack. This read-only command reports whether the fields are populated and checks the paper ID format. It never displays values or contacts either provider.

   ```sh
   docker compose run --rm --no-deps bootstrap check-providers
   ```

3. Use a dedicated read-only vault token for ordinary starts. Follow the [IBKR gateway guide](docs/ibkr.md) to prepare the paper container on Docker Desktop or configure an existing host gateway. Choose [Cloudflare R2 for paper](docs/history.md#cloudflare-r2-for-paper) or follow the [local storage guide](docs/history.md#register-the-local-data-directory-once) to verify the external volume and generate a store UUID. Merge both sets of settings into one local `compose.override.yaml`. A missing bind source prevents Compose startup. To inspect the empty console first, omit the override.

4. Build and start. If registering the external store for the first time, run the explicit registration command from the storage guide **between** build and startup. Never register an existing data tree.

   ```sh
   docker compose build
   docker compose up -d
   docker compose ps -a
   ```

   Open [the paper console](http://127.0.0.1:8080) and sign in with the Owner item's generated password. Without an external drive or Gateway configuration, use `docker compose -f compose.yaml up -d --build`. The console and journal work independently of either provider. A successful bootstrap exits with code 0.

5. For a controlled secret reload, stop the project with `docker compose down`, then run `docker compose up -d` and reconnect. Do not include `-v`. The named PostgreSQL volume preserves the journal. In-flight historical jobs return to the queue on worker restart and recheck existing partitions. Sign out to revoke the browser session. Disconnect separately to stop IBKR monitoring.

## Acceptance on real services

| Check | Expected result |
|---|---|
| Overview | PAPER, masked account or Unlinked, engine off. Missing observations have no invented values. Light and dark preferences survive reload. |
| Accounts | Sign in at IBKR and connect. Compare account suffix, cash, buying power, positions, orders and executions. Reconcile and check the timestamp advances. Wrong account, competing session or failed authentication prevents a usable snapshot. |
| Market data | Confirm existing entitlements and private retention rights. Request two completed sessions for one ticker, check downloaded sessions, inspect the manifest and export CSV. Repeat for reuse. Repeat with a different interval. Review missing sessions explicitly. |
| Journal | Sign-ins, disconnects, Stop and acquisition outcomes are recorded. In observation mode, verify Stop leaves broker orders unchanged. In an armed run, Stop inhibits entries and requests cancellation of known strategy buys. |
| Recovery | Restart the worker. Confirm the UI returns to disconnected, the journal survives, and a fresh Connect is required. Check drive identity before restarting downloads. |

The worker reconciles approximately every 20 seconds during observation and more often during an active paper run. A failed read clears the displayed snapshot. A successful snapshot older than 90 seconds is stale. The app does not sign in to IBKR, supply MFA, switch accounts, close unrelated positions or certify that an account is flat. Review discrepancies directly at IBKR.

## Production observation only

Use a separate live vault, service token, host settings, gateway session and Compose project. Do not reuse the paper environment file. Use an owner-only `.env.live` with the same two keys. Unset any exported paper values first since the shell takes precedence over the env file. Live requires a trusted HTTPS certificate covering 127.0.0.1 at `tls/cert.pem` and corresponding `tls/key.pem`, readable by container UID 10001 only for the private key. Ensure the TLS directory is mounted read-only and keep the broker gateway private.

```sh
docker compose --env-file .env.live -f compose.yaml -f compose.live.yaml build bootstrap
docker compose --env-file .env.live -f compose.yaml -f compose.live.yaml run --rm --no-deps bootstrap provision
```

Use the generated **Arcturus Trader Live** items in that vault. Configure the Live Providers account ID and put the Live Owner `totp_secret` in your authenticator as a 30-second, six-digit SHA-1 TOTP. Use the broker's read-only permissions. Put the separate live gateway pin and optional data mounts in `compose.local-live.yaml`. Switch to the live vault's read-only bootstrap token before starting.

```sh
docker compose --env-file .env.live -f compose.yaml -f compose.live.yaml -f compose.local-live.yaml up -d --build
```

Visit [the live console](https://127.0.0.1:8443). Use only one publisher for the shared store. Do not run concurrent independent writers. Live trading requires a separate future release and owner approval.

## Operations and development

FastAPI serves the Vite build. A separate worker uses the same Python image. PostgreSQL owns the command version, idempotency keys, four-hour sessions, snapshots, jobs and journal. An advisory lock prevents simultaneous workers for a deployment. The service named `mounts` keeps three memory-backed volumes mounted across bootstrap exit. It has no network or secret file read permissions. Treat Docker administration as privileged. The local Collector sends OTLP diagnostics to bounded Docker logs. Never expose internal services publicly.

```sh
uv sync --locked
uv run pytest -q
uv run ruff check trader tests ops
(cd frontend && npm ci && npm run build)
docker compose config -q
docker compose -f compose.yaml -f compose.live.yaml config -q
```

For an isolated observation-only paper console without strategy exposure, `uv run python ops/check_paper.py` prompts for the console password and tests access, CSRF, profile isolation, replay, stale versions and session revocation. It records two Stop commands and makes no provider calls. Use Python 3.12 and Node 24. No market fixtures are needed.

The [verification notes](docs/verification.md) distinguish completed checks from provider acceptance still needed on the operator host.
