#!/usr/bin/env bash
# Deploy the PROFITRA Telegram webhook worker. Free plan, no credit card.
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v npx >/dev/null 2>&1; then echo "Node.js is required."; exit 1; fi

echo "1) Cloudflare login (free account, no card):"
npx wrangler login

echo "2) D1 database:"
OUTPUT="$(npx wrangler d1 create profitra-state 2>&1 || true)"
DB_ID="$(printf '%s' "$OUTPUT" | grep -o 'database_id = "[^"]*"' | head -1 | cut -d'"' -f2 || true)"
if [ -n "$DB_ID" ]; then
  sed -i.bak "s/REPLACE_WITH_YOUR_D1_DATABASE_ID/$DB_ID/" wrangler_bot.toml
else
  echo "Set database_id in wrangler_bot.toml, then continue."
fi

echo "3) Apply schema:"
npx wrangler d1 execute profitra-state --file=schema_bot.sql --remote

echo "4) Secrets (entered interactively; never written to files):"
echo "   npx wrangler secret put TELEGRAM_BOT_TOKEN"
echo "   npx wrangler secret put ALLOWED_USER_IDS"
echo "   npx wrangler secret put WEBHOOK_SECRET"
echo "   npx wrangler secret put READ_TOKEN"

echo "5) Deploy:"
npx wrangler deploy --config wrangler_bot.toml

echo
echo "6) Set the Telegram webhook (replace secrets with your own values):"
echo '   curl -F "url=https://profitra-bot.<your-subdomain>.workers.dev/telegram/WEBHOOK_SECRET" \'
echo '        https://api.telegram.org/bot<YOUR_BOT_TOKEN>/setWebhook'
echo
echo "7) Store the same values as GitHub repository secrets:"
echo "   PROFITRA_CF_ACCOUNT_ID, PROFITRA_CF_D1_ID, PROFITRA_CF_API_TOKEN"
