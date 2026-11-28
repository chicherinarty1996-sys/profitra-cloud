# Telegram bot registration (do it yourself)

PROFITRA does not invent tokens and never asks for your personal data. Create the
bot yourself:

1. Open Telegram, find **@BotFather**, send `/newbot`.
2. Choose a name (e.g. `PROFITRA`) and a unique username ending in `bot`.
3. BotFather returns a token. Copy it.
4. Get your numeric user ID: send `/start` to **@userinfobot** (or
   **@getmyid_bot**). Copy the `Id` field.
5. On the machine running PROFITRA, copy `.env.example` to `.env` and set:
   ```
   PROFITRA_TELEGRAM_BOT_TOKEN=<token from BotFather>
   PROFITRA_TELEGRAM_ALLOWED_USER_IDS=<your numeric ID>
   ```
   Multiple owner IDs can be comma-separated. An empty list denies everyone.
6. Restart PROFITRA. Send `/start` to your bot — you should see the main menu.

Cloud deployment (Russia, no VM): do **not** use polling. Set the webhook to the
Cloudflare Worker as described in [`CLOUD_RU.md`](CLOUD_RU.md). All secrets then
live in Cloudflare Secrets and GitHub Secrets, not in `.env` on your PC. The
Worker verifies your user ID before answering any command. The analysis cycle
runs on a Yandex timer every **10 minutes**; GitHub Actions is **manual only**,
and Cloudflare Cron sends notifications every **5 minutes**.

The bot reports PAPER-only, exploratory activity: there is **no proven edge**,
all five strategy families are **RESEARCH/inactive** unless explicitly promoted,
PAPER capital is **5.0** in code (deployed override **10**), and costs are
modelled at **0.26% fee per side / 0.05% slippage / 0.02% spread**.

Optional hardening:
- Keep the allow-list to one owner ID; an empty list denies everyone.
- Rotate the token with BotFather (`/revoke`) if it was ever exposed.
- Never paste the token into chat, issues, screenshots or source files.
- If a token leaks, revoke it with BotFather (`/revoke`) and update `.env`.

Commands: `/start /status /balance /portfolio /mode /learning
/approve_live /pause /resume /stop /help`.

The bottom keyboard has four buttons: status, balance, portfolio and mode.
`/portfolio` shows a "Продать" button for every open position; press it, enter
the amount, and the sell is queued for the next cycle. After a manual sell the
bot keeps scanning but opens no new positions for 10 minutes.
Pause/resume and "promote lessons to LIVE" live inside `/mode`; `/learning`
shows the lessons without mode switches.

All control commands are restricted to the owner allow-list and audited.
`/stop` activates Emergency Stop; it does not close positions automatically.
