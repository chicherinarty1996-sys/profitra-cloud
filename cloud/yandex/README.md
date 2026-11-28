# Bybit relay (Yandex Cloud Functions)

GitHub Actions runners are US-based and Bybit blocks US egress at the CDN, so
signed Bybit requests are relayed through a function running in a Russian
region. Signing still happens in the bot process; this function never receives
the Bybit API secret and forwards only to Bybit V5 hosts.

## Scheduled analysis cycle (removed)

Both Yandex functions (`profitra-cycle`, `profitra-bybit-bridge`) and the
`profitra-cycle-10m` trigger were deleted in November 2026 because they caused
billing charges. The code here is kept only as a historical reference and must
not be deployed. The authoritative PAPER cycle is the GitHub Actions workflow
`PROFITRA cloud cycle` with `cron: '*/30 * * * *'`. Cloudflare Cron runs every
**5 minutes** for notifications only (no orders).

At 10-minute intervals the function runs at 128 MB in ~17–45 seconds. Yandex
requires a billing account (manual top-up without a bank card is possible) and
invocations are charged by tariff: typically a small amount, but **not guaranteed
to be zero**. All analysis is deterministic; no LLM provider is contacted.

Current status: PAPER only, **no proven edge**. PAPER entries are exploratory and
all five strategy families are **RESEARCH/inactive** until explicitly promoted.
PAPER capital defaults to **5.0** in code (deployed override **10**); costs are
modelled at **0.26% fee per side**, **0.05% slippage** and **0.02% spread**.

## Relay cost

Yandex Cloud Functions free tier, every month: 1 000 000 invocations and
10 GB×hours. This relay is called only in LIVE, a few times per cycle, so it
normally fits the free tier — but this is not guaranteed and a billing account
is required. A bank card is **not** mandatory: choose
"пополнение вручную" when creating the account (status `PAY_OR_BIND` permits
free resources).

## Deploy

1. Create a Yandex ID and a billing account in Yandex Cloud, then a folder.
2. In that folder create a service account `profitra-deployer` with roles
   `functions.admin` and `resource-manager.viewer`. Create an **authorized
   key** for it and save the downloaded JSON as `.secrets/yc-key.json`.
   New Yandex ID OAuth tokens are no longer accepted by the IAM API, so an
   authorized key is required. Optionally set `YC_FOLDER_ID` in
   `.secrets/yc.env` if the account has several folders.
3. From the repository root, using the backend virtualenv:

   ```
   pip install httpx "pyjwt[crypto]"
   python cloud/yandex/deploy_bridge.py deploy
   ```

   The script creates the function, makes it publicly invokable (protected by a
   shared token), deploys the code, generates `.secrets/bridge.env` with a
   random relay token if needed, and prints the function ID and invoke URL.
   Secrets are never printed.

4. Put the values into GitHub (the token from `.secrets/bridge.env`):

   - Repository **Variable** `PROFITRA_BYBIT_BRIDGE_URL` = printed invoke URL
   - Repository **Secret** `PROFITRA_BYBIT_BRIDGE_TOKEN` = relay token

5. Test the relay from anywhere:

   ```
   YC_FUNCTION_ID=<printed id> python cloud/yandex/deploy_bridge.py check
   ```

   It performs a read-only call to `GET /v5/market/time` through the relay and
   prints the upstream status. No orders are placed.

## Security notes

- The function allowlists `api.bybit.com` and `api-testnet.bybit.com` only,
  paths must start with `/v5/`, and methods are limited to GET/POST.
- Only Bybit signature headers are forwarded; hop-by-hop headers are dropped.
- The shared token is compared with `hmac.compare_digest`.
- The Bybit key used to sign requests must remain Spot read/write with
  withdrawal disabled. Even if the relay were compromised, it cannot withdraw
  funds and replayed signatures expire in 5 seconds.
