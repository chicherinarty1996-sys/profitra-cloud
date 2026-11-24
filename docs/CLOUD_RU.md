# Облачная архитектура PROFITRA для РФ (0 ₽, без карты, без VM)

## Почему именно так

Проверено 2026-11-24:

| Платформа | Почему не подходит / подходит |
|---|---|
| Oracle Cloud Always Free | Регистрация из РФ невозможна — исключена |
| Google Cloud Run / Cloud Functions | Нужен billing account и карта — исключена |
| Hugging Face Spaces | Бесплатные CPU-спейсы засыпают и требуют PRO для новых — исключена |
| Render / Fly.io / Railway | Спящий хостинг или карта — исключены |
| Supabase Free | БД засыпает на 7 дней и требует ручного включения — риск потери состояния |
| **Neon Free** | Postgres, 1 ГБ, 100 CU-часов, scale-to-zero и **авто-пробуждение** при подключении; вход через GitHub, без карты — выбрана |
| **Cloudflare Workers Free** | 100 000 запросов/сутки, без карты, работает из РФ — выбран для вебхука бота и API |
| **GitHub Actions** | 2000 бесплатных минут/мес для приватного репозитория (неограниченно для публичного) — выбран как планировщик |

Итог: **Neon (данные) + GitHub Actions (вычисления по расписанию) + Cloudflare Worker (Telegram и read-only API)**.
Компьютер пользователя не нужен. Секреты хранятся только в GitHub Secrets и
Cloudflare Secrets.

## Что важно понимать

Это **событийная, а не непрерывно работающая система**. GitHub Actions запускает
цикл раз в 30 минут. Между запусками новый ордер не может быть отправлен вообще,
поэтому состояние не теряется, а команды `/pause` и `/stop` применяются в
ближайшем цикле. Этого достаточно для PAPER Trading. Для LIVE такая задержка
недопустима — LIVE остаётся заблокированным.

## Шаг 1. Neon — база данных

1. Зайдите на `https://neon.tech`, войдите через GitHub (бесплатно, без карты).
2. Создайте проект (region ближе к вам), база `neondb`.
3. Скопируйте connection string вида
   `postgresql://user:password@ep-.../neondb?sslmode=require`.
4. Добавьте его в GitHub Secrets как `PROFITRA_DATABASE_URL`.
   **Не вставляйте его в код, README или `.env`, который попадёт в репозиторий.**

## Шаг 2. GitHub Secrets

В репозитории: Settings → Secrets and variables → Actions → New repository secret.

Обязательные:
- `PROFITRA_DATABASE_URL` — строка подключения Neon;
- `PROFITRA_API_TOKEN` — сгенерируйте через `python scripts/generate_secrets.py`;
- `PROFITRA_CF_ACCOUNT_ID` — Cloudflare Account ID (правый сайдбар дашборда);
- `PROFITRA_CF_D1_ID` — ID базы D1 `profitra-state`;
- `PROFITRA_CF_API_TOKEN` — API-токен Cloudflare с правами **D1 Edit**;
- `PROFITRA_TELEGRAM_ALLOWED_USER_IDS` — ваш numeric user ID (дублируется в Worker).

Необязательные (бесплатные LLM):
- `PROFITRA_GROQ_API_KEY` или `PROFITRA_GEMINI_API_KEY` / `PROFITRA_OPENROUTER_API_KEY`.

Воркфлоу: `.github/workflows/profitra-cycle.yml`, расписание `*/30 * * * *`.
Проверить вручную: Actions → PROFITRA cloud cycle → Run workflow.

## Шаг 3. Cloudflare Worker

```bash
cd cloud/cloudflare
bash deploy_bot.sh
```

Скрипт создаст D1, применит схему и предложит ввести 4 секрета:
`TELEGRAM_BOT_TOKEN` (у вас уже есть), `ALLOWED_USER_IDS`, `WEBHOOK_SECRET`,
`READ_TOKEN`. Последние два сгенерируйте, например:
`python -c "import secrets; print(secrets.token_urlsafe(24))"`.

После деплоя установите вебхук (подставьте свои значения):

```bash
curl -F "url=https://profitra-bot.<subdomain>.workers.dev/telegram/<WEBHOOK_SECRET>" \
     https://api.telegram.org/bot<BOT_TOKEN>/setWebhook
```

Бот уже создан вами — ничего пересоздавать не нужно.

## Шаг 4. Веб-интерфейс

Фронтенд читает данные через Worker, поэтому при сборке задайте:

```bash
cd frontend
echo "VITE_API_BASE_URL=https://profitra-bot.<subdomain>.workers.dev/api" > .env.local
npm run build
```

Статические файлы `frontend/dist` можно задеплоить на Cloudflare Pages
(бесплатно, без карты) или открыть локально через `npm run dev`. Заголовок
`X-PROFITRA-TOKEN` вводится в поле API token в шапке интерфейса — используйте
то же значение, что `READ_TOKEN` в Worker.

## Лимиты и честность

- 30-минутный интервал: 48 запусков/день × ~1–2 мин ≈ 1400–2800 мин/мес.
  При превышении 2000 мин приватного репозитория сделайте интервал 60 минут
  (`cron: '0 * * * *'`) — это ~600–1200 мин/мес.
- D1 Free: 5 ГБ хранилища, 5 млн чтений / 100 тыс. записей в сутки — с запасом.
- Neon Free: 1 ГБ и 100 CU-часов — при кратких запусках хватает надолго.
- Cloudflare Cron на Workers Free пока не используется: вебхук и API работают
  только по запросу, а состояние обновляется заданиями Actions.
- Гарантии 24/7 нет: задержка GitHub Actions при перегрузке возможна.
  Для LIVE эта архитектура непригодна — она остаётся заблокированной.
- Никаких расходов и автоматических списаний нет. Все сервисы остаются в
  бесплатных тарифах; платные функции не включаются.

## Симуляция и самообучение

PAPER — это полноценная симуляция на настоящих рыночных ценах: виртуальный
капитал, комиссия, спред, проскальзывание, частичное исполнение и отмены.
Результат не означает, что сделки совершались с реальными деньгами.

Самообучение (`PerformanceLearner`) раз в цикл разбирает закрытые PAPER-сделки:
находит паттерны с устойчиво отрицательным результатом (стратегия, низкая
уверенность ИИ, широкий спред, волатильность, час торговли) и сохраняет уроки
с доказательствами: число проб, винрейт, средний PnL. На их основе меняются
**только PAPER-параметры**: порог уверенности и веса стратегий (не более чем
 вдвое). Риск-лимиты неизменны, LIVE не включается и уроки в LIVE не применяются.
Перенос опыта в реальную торговлю требует отдельного разрешения владельца и 30 дней
PAPER. Прошлый результат PAPER не гарантирует будущий.

В боте: `/mode` — объяснение симуляции, `/learning` — накопленные уроки.
В веб-интерфейсе: раздел Self-Learning и статус симуляции на Dashboard.

## Развёрнутый экземпляр

- Репозиторий: `https://github.com/chicherinarty1996-sys/profitra-cloud` (приватный)
- Web UI: `https://profitra-ui.chicherinarty1996.workers.dev`
- Bot/read API Worker: `https://profitra-bot.chicherinarty1996.workers.dev`
- GitHub Actions: workflow `PROFITRA cloud cycle` (раз в 30 минут, есть ручной запуск)
- База: Neon Free `profitra`; D1 `profitra-state`

Токен в браузере сохраняется в localStorage страницы UI — вводить его вручную
не требуется, если открывать UI в том же Chrome.

