# IB Gateway in Docker

Use the [paper stack](../README.md#quick-start-on-the-docker-host) on an awake, trusted machine. Compose runs [IB Gateway 10.50.1l with IBC](https://github.com/gnzsnz/ib-gateway-docker/releases/tag/v10.50.1l-stable). The worker uses one TWS socket with client ID 17. Only the worker and Gateway share the broker network. Keep **Read-Only API** on for observation.

## Sign in to paper

1. In the paper vault set `IBKR/ibkr_account` to the exact individual paper account ID. Start with a clean Compose configuration. Remove old broker overrides from the Compose file list. Verify directly with IBKR that no strategy positions or orders remain before discarding any local state.
2. Start the stack and read the temporary VNC password in a private terminal.

   ```sh
   docker compose config --quiet
   docker compose up -d --build
   docker compose exec ib-gateway cat /tmp/vnc-password
   ```

3. Open a VNC viewer on `127.0.0.1` port `5901`. On macOS, use Finder → Go → Connect to Server → `vnc://127.0.0.1:5901`. Enter the VNC password, select **Paper Trading** in Gateway and complete IBKR login and MFA there. The password for the viewer changes on every container start. Keep it out of logs and chat. Never publish the viewer or API to the network.
4. Open [Accounts](http://127.0.0.1:8080/#accounts) and select **Connect IBKR**. Compare the masked suffix, sync time, balances, positions, open orders and executions with IBKR. Only a verified, complete read shows **Observing**. Check quotes and AUD per USD separately. Neither is required to observe the account.

For cloud dev, use the same stack only when the registry and IBKR are reachable. Forward remote loopback ports 5901 and 8080 over private SSH to your machine. Use a different local port if needed. Otherwise run the same checks on local Docker Desktop. Never run two Gateway sessions for the same login.

## Check recovery without orders

- With entries off, run `docker compose restart ib-gateway`. Expect **Reconnecting** and no usable snapshot. Read the new VNC password and sign back in if prompted. Verify observation resumes within 60 seconds of authenticated API availability, with no duplicate subscriptions or automatic Start.
- Sign out in Gateway. Verify the console asks you to check login and MFA. Sign in again and check the sync time advances. Select **Disconnect** while idle and confirm retries stop. Closing the browser alone leaves the worker running.
- If the account is wrong or more than one is visible, correct the session and select **Connect IBKR** again. Resolve competing sessions directly at IBKR. Never switch accounts with open strategy exposure.
- Gateway schedules restart at 11:45 pm New York time. IBKR can require periodic sign-in. During any interruption inspect working orders and protection at IBKR. New entries remain off until a fresh [supervised Start](paper.md).

For connection failures, check `docker compose ps` and the Gateway window. Confirm API access and paper port 4002 in Gateway. The container forwards this internally to `ib-gateway:4004`. Do not map either port to the host. A separately configured [live observation](../README.md#production-observation-only) uses VNC port 5902 and internal endpoint `ib-gateway:4003` with its own credentials and read-only permissions.
