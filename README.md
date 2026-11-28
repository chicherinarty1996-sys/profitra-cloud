# PROFITRA

Autonomous multi-market trading & portfolio management platform.
**Current mode: PAPER only. LIVE trading is blocked until you explicitly approve it.**

PROFITRA researches markets, analyses data and news, forms hypotheses, evaluates
five independent strategy families, backtests them with explicit costs, simulates
execution with fees/slippage/partial fills, enforces an independent Risk Manager,
tracks a portfolio, and exposes everything through a protected API, Telegram bot
and web UI.

**No proven edge and no guaranteed profit.** PAPER entries are exploratory;
backtest and simulation results are not evidence of future profitability. All
five strategy families are currently **RESEARCH/inactive** unless a family is
explicitly promoted (ADMITTED/active). When there is no safe opportunity,
PROFITRA waits.

---

## Architecture for Russia (selected 2026-11-24, zero budget)

Oracle Cloud is unavailable from RU, so the platform is event-driven instead of
VM-based:

| Concern | Choice | Reason |
|---|---|---|
| Scheduler | GitHub Actions timer, every 30 min | Free allowance covers PAPER cycles; no VM and no card |
| Database | Neon Free Postgres (1 GB, auto-wake) | Supabase requires manual resume after 7 days; Neon wakes on connect |
| Bot & read API | Cloudflare Worker + D1 | Free without card, works from RU, no inbound port/TLS needed |
| Notifications | Cloudflare Cron, every 5 min | Sends trade/audit messages from D1; it does not place orders |
| Compute limits | 10 ms CPU on Workers | Heavy engine runs in GitHub Actions; Worker only formats/reads state |
| Market data | Bybit public REST V5 (keyless) | Single venue for PAPER prices and LIVE execution; no paid API |
| News | CoinDesk + Cointelegraph RSS (keyless) | Verified reachable; defusedxml; injection filtered |
| Frontend | React + TS + Vite + Tailwind + Recharts | Static build served from Cloudflare Pages or locally |

Full RU setup: [`docs/CLOUD_RU.md`](docs/CLOUD_RU.md).
Worker details: [`cloud/cloudflare/README.md`](cloud/cloudflare/README.md).
The aiogram bot remains available for local development; in the cloud the owner
interacts through the Worker webhook.

**Continuous 24/7 execution is not claimed.** Cycles are triggered by GitHub
Actions every 30 minutes.
Between scheduled runs no order can be placed, state stays in Neon, and queued
commands apply at the next cycle. Cloudflare's 5-minute Cron only delivers
notifications. LIVE trading stays blocked in this architecture.

---

## Quick start (development, no external accounts needed)

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python -m profitra.main all
```

API: `http://127.0.0.1:8000/docs` — health is public; every other endpoint needs
`Authorization: Bearer <PROFITRA_API_TOKEN>`. If no token is configured, one is
generated and stored in the database, then printed once in the server log.

Frontend:

```powershell
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173` and enter the API token in the header field.

The Telegram bot is already created by you. For local development, put its token
and your user ID into `.env` (`PROFITRA_TELEGRAM_BOT_TOKEN`,
`PROFITRA_TELEGRAM_ALLOWED_USER_IDS`). For the cloud deployment follow
[`docs/CLOUD_RU.md`](docs/CLOUD_RU.md) instead — the token goes to Cloudflare
Secrets, your user ID goes to both Cloudflare and GitHub Secrets.

All decisions are deterministic: technical factors, risk rules and learned
PAPER parameters. The platform has no LLM dependency and sends no data to AI
providers.

---

## Safety guarantees implemented

- Every order passes `RiskManager`; there is no code path that skips it (tested).
- Risk limits are frozen settings: AI, API and Telegram cannot change them.
- LIVE needs **three environment gates + DB owner approval + 30 paper days +
  healthy components**. It is off by default and is never auto-enabled.
- Emergency Stop blocks new orders, saves state, logs the reason and notifies
  the owner. It does **not** force-close positions automatically.
- Idempotency keys, an order state machine and exchange reconciliation prevent
  blind retries. Unknown LIVE outcomes are queried, never resent.
- No leverage, margin, futures, options or spot shorting.
- External news is untrusted: XML is parsed safely, instruction-like text is
  detected and ignored, and items are never marked verified.
- Secrets live only in environment variables / local `.env` (git-ignored).
  API responses and logs never expose them.

No real orders, real funds, private exchange keys or paid services are used by
the default pipeline. Paper capital is virtual.

---

## Tests

```powershell
cd backend
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python -m ruff check .
```

Coverage includes unit, integration, simulation and safety tests: indicators,
fees/PnL, risk blocks, strategy signals, cost-aware backtesting, prompt injection,
database/backup round-trip, API auth and endpoints, LIVE lock, emergency stop,
idempotency and restart-safe cash.

---

## Honest limitations

- PAPER capital is **5.0 quote units in code** (≈450 RUB); the deployed instance
  overrides it to **10**. The platform assumes **0.26% fee per side**, **0.05%
  slippage** and **0.02% spread**, shared by PAPER simulation and backtests.
- There is **no proven edge**. PAPER entries are exploratory, and the five
  strategy families are RESEARCH/inactive unless explicitly promoted. Past
  PAPER or backtest results never guarantee future outcomes.
- At 10 USD capital and a 60% position cap (≈6 USD), every entry must clear
  Bybit's **≈5 USD minimum order amount**. Round-trip costs are ≈0.64% of
  notional, so a 1% ATR target needs roughly a 53% target-hit rate to break even.
  There is no measured hit rate, so profitability is unproven.
- Backtests are **research-only**: they test strategy signals with realistic
  costs and next-bar execution, but do **not** replay the deployed PAPER policy
  (exploratory entries, ATR exits, grid/pairs, risk gates). `POST
  /strategies/validate` adds train/validation/walk-forward checks for a single
  research strategy; it is not a validation of bot PnL.
- The deployment uses no paid cloud VM or VM-like runtime. GitHub Actions,
  Cloudflare and Neon are used within their free allowances; exceeding an
  allowance could still incur charges, so usage should be watched.
- Small capital (100–500 RUB) will often make trading economically pointless.
  The engine will keep analysing and will block uneconomic orders — by design.
- Paper Trading requires 30 calendar days before LIVE can even be considered;
  good backtests alone never promote a strategy.
- No LLM is used: analysis is deterministic and does not adapt to news meaning.
- Exchange jurisdiction/availability for Bybit must be checked by you before
  any real trading. The private adapter is prepared but disabled.
- Tax export is operational CSV, not an official tax document.
