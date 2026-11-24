# Free Cloud LLM keys (optional)

AI hypotheses are optional. Without a key PROFITRA uses deterministic analysis,
records it transparently, and blocks decisions that genuinely require LLM
interpretation. Never use a paid model or add payment details.

## Groq (default)

1. Sign up at `https://console.groq.com` (free, no card required).
2. Create an API key in the API Keys section.
3. Set in `.env`:
   ```
   PROFITRA_LLM_PROVIDER=groq
   PROFITRA_GROQ_API_KEY=<your key>
   PROFITRA_LLM_MODEL=openai/gpt-oss-120b
   ```

## Google Gemini

1. Get a key at `https://aistudio.google.com/app/apikey` (free tier).
2. Set:
   ```
   PROFITRA_LLM_PROVIDER=gemini
   PROFITRA_GEMINI_API_KEY=<your key>
   PROFITRA_LLM_MODEL=gemini-3.8-flash
   ```

## OpenRouter (free models only)

1. Register at `https://openrouter.ai`, create a key.
2. Choose a model whose ID ends in `:free`.
3. Set:
   ```
   PROFITRA_LLM_PROVIDER=openrouter
   PROFITRA_OPENROUTER_API_KEY=<your key>
   PROFITRA_LLM_MODEL=<model>:free
   ```

## Automatic failover

The platform tries providers in `PROFITRA_LLM_PROVIDER_ORDER` (default
`groq,gemini,openrouter`). On an API error, rate limit (429) or timeout the
current provider gets a 5-minute cooldown and the next free provider is used.
A real deployment currently uses `groq,openrouter,gemini` because Google's free
endpoint can return 503 under load. OpenRouter must use a model whose ID ends
in `:free`; the configured slug is
`nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`. No paid model is ever selected.

## Quota protection

`PROFITRA_LLM_DAILY_TOKEN_BUDGET` and `PROFITRA_LLM_DAILY_REQUEST_BUDGET` are hard
caps persisted in the database, so a process restart cannot reset them. Results
are cached. On rate-limit or error the system logs a warning and falls back to
deterministic analysis; it never switches to a paid model.

Free tiers can change at any time. Re-check provider terms before relying on
them. Never send secrets, private keys or personal data to an LLM.
