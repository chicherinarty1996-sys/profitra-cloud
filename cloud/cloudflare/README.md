# PROFITRA — Cloudflare Worker (Telegram + API)

Works from Russia on the free plan, no bank card. The Worker holds no trading
logic and no exchange keys. It only:

- accepts Telegram webhook updates at `/telegram/<WEBHOOK_SECRET>`;
- verifies the owner's user ID against `ALLOWED_USER_IDS`;
- answers commands from the newest snapshot in D1 (`bot_state`);
- queues control commands in D1 (`commands`) for the scheduled GitHub Actions run;
- serves the frontend API at `/api/<endpoint>` with `X-PROFITRA-TOKEN`.

All trading computation happens in the Yandex Cloud Function, triggered by the
`profitra-cycle-10m` timer every **10 minutes**. GitHub Actions is **manual only**
(deploy / Run workflow). Cloudflare Cron runs every **5 minutes** to deliver
trade/audit notifications from D1; it never places orders. Commands take effect
at the next cycle (up to 10 minutes), which is safe because no orders can be
placed between runs.

Current status: PAPER only, **no proven edge**. PAPER entries are exploratory and
all five strategy families are **RESEARCH/inactive** until explicitly promoted.
PAPER capital defaults to **5.0** in code (deployed override **10**); costs are
modelled at **0.26% fee per side**, **0.05% slippage** and **0.02% spread**.

Files: `bot_worker.py`, `formatting.py`, `schema_bot.sql`,
`wrangler_bot.toml`, `deploy_bot.sh`.

Deploy: `bash deploy_bot.sh`. Secrets are typed into `wrangler secret put` and
stored encrypted by Cloudflare — never in this repository.

## Secrets and fail-closed checks

Required secrets: `TELEGRAM_BOT_TOKEN`, `WEBHOOK_SECRET`, `READ_TOKEN`,
`ALLOWED_USER_IDS`.

- `/telegram/<WEBHOOK_SECRET>` and `/cron` compare the supplied secret in
  constant time. An **empty** configured secret rejects every request with 401 —
  there is no unauthenticated fallback.
- Optional `TELEGRAM_WEBHOOK_SECRET_TOKEN`: set it with
  `npx wrangler secret put TELEGRAM_WEBHOOK_SECRET_TOKEN` and pass the same value
  as `secret_token` to Telegram's `setWebhook`. When configured, every webhook
  must carry a matching `X-Telegram-Bot-Api-Secret-Token` header; a missing or
  mismatched header is rejected with 401. When it is not configured, the header
  check is skipped.
- `/api/*` requires `X-PROFITRA-TOKEN: <READ_TOKEN>` for both GET and POST; an
  empty `READ_TOKEN` rejects everything with 401.

Example with Telegram's own secret:

```bash
curl -F "url=https://profitra-bot.<your-subdomain>.workers.dev/telegram/WEBHOOK_SECRET" \
     -F "secret_token=TELEGRAM_WEBHOOK_SECRET_TOKEN_VALUE" \
     https://api.telegram.org/bot<YOUR_BOT_TOKEN>/setWebhook
```

## Telegram reliability

Each update with an `update_id` is recorded in `telegram_updates` (see
`schema_bot.sql`) before any work is done. Telegram retries are ignored with
`{"ok": true, "duplicate": true}` and never queue a second command. A pending
sell amount (`pending_actions`) expires after 15 minutes; a stale entry is
deleted and treated as absent. Logs contain the user id and command only — never
the message text.

## Frontend API (`/api/...`)

GET keeps its previous behaviour: `/api/health`, `/api/state`, or any snapshot
key such as `/api/system/mode`. `/api/health` additionally reports
`meta.stale` (true when the snapshot's `meta.ts` is older than 20 minutes or
missing); no internals are exposed.

POST queues a command and returns `{"queued": "<command>", "status": "PENDING"}`:

| POST path | D1 command | Body (`reason`) |
| --- | --- | --- |
| `system/pause` | `pause` | optional reason |
| `system/resume` | `resume` | optional reason |
| `system/stop` | `stop` | optional reason |
| `system/reset-stop` | `reset_stop` | required: `owner confirmed` |
| `system/mode` | `mode_paper` / `mode_live` | required: `PAPER` / `LIVE` |
| `learning/promote` | `learning_promote` | optional reason |
| `markets/scanner/run` | `scan` | optional reason |

Unknown POST paths return 404; a missing/invalid `reason` for `system/mode` or
`system/reset-stop` returns 400. Body values are stored as plain strings via
D1 bind parameters. Owner-gated commands (`mode_*`, `learning_promote`) are
attributed to the first `ALLOWED_USER_IDS` entry unless the body supplies a
numeric `args` value.
