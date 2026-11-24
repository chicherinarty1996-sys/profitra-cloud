# PROFITRA

Autonomous multi-market trading & portfolio management platform.
**Current mode: PAPER only. LIVE trading is blocked until you explicitly approve it.**

PROFITRA researches markets, analyses data and news, forms hypotheses, runs five
independent strategy families, backtests them with real costs, simulates execution
with fees/slippage/partial fills, enforces an independent Risk Manager, tracks a
portfolio, and exposes everything through a protected API, Telegram bot and web UI.

**No guaranteed profit. No artificial trading activity. When there is no safe
opportunity, PROFITRA waits.**

---

## Architecture for Russia (selected 2026-11-24, zero budget)

Oracle Cloud is unavailable from RU, so the platform is event-driven instead of
VM-based:

| Concern | Choice | Reason |
|---|---|---|
| Scheduler | GitHub Actions, every 30 min | 2000 free min/month for a private repo; no card, works from RU |
| Database | Neon Free Postgres (1 GB, auto-wake) | Supabase requires manual resume after 7 days; Neon wakes on connect |
| Bot & read API | Cloudflare Worker + D1 | Free without card, works from RU, no inbound port/TLS needed |
| Compute limits | 10 ms CPU on Workers | Heavy engine runs in Actions; Worker only formats/reads state |
| Market data | Kraken public REST (keyless), Coinbase fallback | Both verified reachable; no paid API |
| News | CoinDesk + Cointelegraph RSS (keyless) | Verified reachable; defusedxml; prompt-injection filtered |
| LLM | Groq / Gemini / OpenRouter free models | Pluggable, hard daily caps, deterministic fallback |
| Frontend | React + TS + Vite + Tailwind + Recharts | Static build served from Cloudflare Pages or locally |

Full RU setup: [`docs/CLOUD_RU.md`](docs/CLOUD_RU.md).
Worker details: [`cloud/cloudflare/README.md`](cloud/cloudflare/README.md).
The aiogram bot remains available for local development; in the cloud the owner
interacts through the Worker webhook.

**Continuous 24/7 execution is not claimed.** Between scheduled runs no order can
be placed, state stays in Neon, and queued commands apply at the next run.
LIVE trading stays blocked in this architecture.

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

To enable AI hypotheses, set one free key in `.env` or GitHub Secrets
([instructions](docs/LLM_SETUP.md)). Without a key, analysis stays fully
deterministic and no LLM-dependent decisions are made.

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
  detected and never sent to an LLM, and items are never marked verified.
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

- Small capital (100–500 RUB) will often make trading economically pointless.
  The engine will keep analysing and will block uneconomic orders — by design.
- Paper Trading requires 30 calendar days before LIVE can even be considered;
  good backtests alone never promote a strategy.
- Free LLM quotas are not guaranteed. When exhausted or unavailable, the system
  falls back to deterministic analysis and blocks decisions that require AI.
- Exchange jurisdiction/availability for Kraken must be checked by you before
  any real trading. The private adapter is prepared but disabled.
- Tax export is operational CSV, not an official tax document.
