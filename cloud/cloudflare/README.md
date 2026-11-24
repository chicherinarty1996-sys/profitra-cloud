# PROFITRA — Cloudflare Worker (Telegram + read-only API)

Works from Russia on the free plan, no bank card. The Worker holds no trading
logic and no exchange keys. It only:

- accepts Telegram webhook updates at `/telegram/<WEBHOOK_SECRET>`;
- verifies the owner's user ID against `ALLOWED_USER_IDS`;
- answers commands from the newest snapshot in D1 (`bot_state`);
- queues control commands (`/pause`, `/resume`, `/stop`) in D1;
- serves the frontend's read-only API at `/api/<endpoint>` with `X-PROFITRA-TOKEN`.

All computation happens in scheduled GitHub Actions runs (see below). Commands
take effect at the next run (up to 30 minutes), which is safe because no orders
can be placed between runs.

Files: `bot_worker.py`, `formatting.py`, `schema_bot.sql`,
`wrangler_bot.toml`, `deploy_bot.sh`.

Deploy: `bash deploy_bot.sh`. Secrets are typed into `wrangler secret put` and
stored encrypted by Cloudflare — never in this repository.
