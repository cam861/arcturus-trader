# IBKR Web API observation

The worker reads one account through an authenticated [IBKR Client Portal Gateway](https://www.interactivebrokers.com/campus/ibkr-api-page/webapi-doc/). Use the Web API gateway on the Docker host. A TWS or IB Gateway socket cannot serve these HTTP requests. The observation adapter cannot submit or cancel orders, switch accounts or take over another session. A separately gated [paper supervisor](paper.md) handles strategy orders only for an approved paper run.

## Run the paper gateway on Docker Desktop

On macOS, configure the paper vault as described in the [quick start](../README.md#quick-start-on-the-docker-host). Put the official IBKR `clientportal.gw.zip` at the repository root. Use Python 3 and Docker Desktop to prepare the gateway once.

```sh
python3 ops/setup_ibkr.py
```

The script checks the archive against the SHA-256 of the tested distribution. Review any new IBKR release and its configuration before updating the checksum. The script extracts the gateway, generates a machine-local certificate valid for 365 days and pins it in the worker configuration. Keep the ZIP, extracted directory and generated overrides private and out of Git.

The script creates `compose.override.yaml`. If that file already exists, it writes `compose.local-ibkr.yaml` instead. Merge the generated services, worker environment and network into your existing override before starting. Keep any existing storage mounts. The template uses port 5001 and the private Docker subnet `172.23.0.0/28`. If the subnet conflicts, update the subnet and gateway in the override and the matching IP in `clientportal.gw/root/conf.local.yaml` together.

```sh
docker compose config --quiet
docker compose up -d --no-deps ibkr
openssl s_client -connect 127.0.0.1:5001 -servername localhost </dev/null 2>/dev/null |
  openssl x509 -noout -fingerprint -sha256
```

Compare the fingerprint with the setup output, ignoring case and colons. Only proceed past the self-signed certificate warning for the verified [local gateway](https://localhost:5001/). Select **Paper Trading** and complete IBKR sign-in and MFA. Start the remaining services with `docker compose up -d --build` and select **Connect IBKR** in the paper console. Restarting the gateway can require signing in again.

The gateway publishes only on loopback. Other local processes that can reach it may use your authenticated session. Keep it on a trusted machine. To end the session, log out of IBKR and run `docker compose stop ibkr`. Disconnecting the console alone stops observation.

## Use an existing host gateway instead

1. Install and launch Client Portal Gateway per IBKR's instructions. For a standard Unix installation, run `bin/run.sh root/conf.yaml` from the extracted directory. Keep TLS enabled. The usual port is 5000. If another process uses it, choose a free port in the gateway configuration and update both URLs below.
2. Restrict gateway access to this computer and the trusted worker. On Linux the worker connects over the Docker bridge using the host-gateway mapping. Allow the actual worker source in the gateway IP rules and host firewall if needed. Never expose the gateway to the LAN or internet. Anyone with access to the authenticated gateway may have broader privileges than the worker.
3. Verify the gateway certificate locally. When using the bundled self-signed certificate, compare its SHA-256 fingerprint with the certificate in the trusted gateway keystore before using it. Inspect the served certificate on the machine running the gateway with

   ```sh
   openssl s_client -connect 127.0.0.1:5000 -servername localhost </dev/null 2>/dev/null |
     openssl x509 -noout -fingerprint -sha256
   ```

4. Merge these worker settings into local `compose.override.yaml`. Replace the marker with the verified fingerprint after the equals sign. Colons are accepted. Omit the pin only if the worker trusts the issuing CA and the certificate covers the configured host. The pin authenticates the entire leaf certificate on every connection, so verify a replacement before updating it.

   ```yaml
   services:
     worker:
       environment:
         GATEWAY: https://host.docker.internal:5000/v1/api
         GATEWAY_CERT_SHA256: "REPLACE_WITH_VERIFIED_SHA256"
   ```

5. Add the **exact account ID** in 1Password. For paper, use the `IBKR` item and field `ibkr_account`. For production observation use the separate live vault, `Arcturus Trader Live Providers` and the same field name. This release supports individual IDs with paper prefix `DU` or `DUR`, or live prefix `U`, followed by 5–12 digits. Aliases, adviser accounts and account groups are unsupported. Keep broker passwords and MFA codes out of Arcturus.
6. Open [the local gateway login](https://localhost:5000) in the host browser. Select the intended mode, sign in and complete IBKR's authentication. Use read-only broker permissions for production. Keep environments isolated and use a separate gateway session for each. IBKR can require periodic interactive reauthentication.

## Check a real account

- Start the matching deployment after provisioning or changing the vault item. If using explicit Compose file flags, include `-f compose.override.yaml` as well as the relevant deployment files.
- Select **Connect**. Verify the masked suffix, environment and sync age. Compare balances, positions and order statuses with IBKR. The adapter also reads today's executions and currency ledgers. IBKR can include completed and cancelled orders. A missing amount is unknown. Never infer a flat position from an unavailable result.
- A valid gateway login can outlast the [IBKR brokerage session](https://www.interactivebrokers.com/docs/web-api/authentication/trading). On an idle paper connection request, Arcturus checks that the gateway can see the configured paper account before requesting a missing session once with `compete=false`. It waits two seconds and verifies the session and selected account before loading balances. Live observation and background monitoring never initialize a session.
- If IBKR cannot start the paper brokerage session, check [IBKR service availability](https://www.interactivebrokers.com/en/software/systemStatus.php) and retry **Connect IBKR** after any reset. Resolve a competing session directly at IBKR. If the gateway login itself has expired, sign in again first.
- For a paper sign-in token error, sign in at the gateway with the dedicated paper username and password. If the paper password matches the live one, [IBKR's guidance for this token error](https://www.interactivebrokers.com/docs/third-party-integrations/trading-view/faq) recommends setting a distinct paper password under **Settings → Paper Trading Account** in the live Client Portal. If the credentials are already distinct and the error persists, give IBKR API support the time, HTTP status and endpoint `/iserver/auth/ssodh/init`. Keep passwords and session tokens private.
- Wait at least 15 seconds before manual **Reconcile** to limit request pacing. A first order query can report a snapshot still loading. If that happens, retry after the wait. Verify that the sync time advances. The timestamp marks the start of a successful observation. IBKR can cache individual portfolio fields, so these values do not establish real-time market data entitlement.
- **Disconnect** ends observation in Arcturus. Log out separately at IBKR. Reconnect while logged out to check the sign-in warning. After signing back in, reconnect and check that new observations resume with entries disabled.
- In an isolated paper deployment, an incorrect allowlisted account must fail before balances are displayed. Restore the intended account through 1Password and rerun bootstrap. On competing sessions, stale responses or portfolio discrepancies, inspect IBKR directly.

The worker checks brokerage authentication and the selected account before and after each read. It obtains summary, ledger, paginated positions, orders and executions through fixed GET endpoints. During account observation the only POST checks `/iserver/auth/status`. A missing required response, a mismatched account or a read lasting over 20 seconds invalidates the observation. To observe streaming quotes, configure [the optional paper watchlist](operations.md). Keep execution disabled through qualification.
