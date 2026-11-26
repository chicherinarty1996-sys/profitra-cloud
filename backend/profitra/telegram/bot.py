"""Telegram control interface. Every control command is owner-gated and audited."""

from __future__ import annotations

import asyncio
import html

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.types import BotCommand, CallbackQuery, Message

from profitra.application import ProfitRaApplication
from profitra.core.errors import ProfitRaError
from profitra.core.logging import get_logger
from profitra.telegram.keyboards import main_menu
from profitra.telegram.notifications import NotificationService
from profitra.telegram.security import audit_command, is_owner

logger = get_logger(__name__)

COMMANDS = [
    BotCommand(command="start", description="Главное меню"),
    BotCommand(command="status", description="Состояние системы"),
    BotCommand(command="balance", description="Баланс"),
    BotCommand(command="portfolio", description="Портфель"),
    BotCommand(command="markets", description="Рынки"),
    BotCommand(command="scanner", description="Сканер"),
    BotCommand(command="strategies", description="Стратегии"),
    BotCommand(command="performance", description="Результаты"),
    BotCommand(command="trades", description="История сделок"),
    BotCommand(command="risk", description="Риск-менеджер"),
    BotCommand(command="activity", description="Активность ИИ"),
    BotCommand(command="learning", description="Самообучение"),
    BotCommand(command="mode", description="Режим симуляции"),
    BotCommand(command="approve_live", description="Одобрить LIVE"),
    BotCommand(command="pause", description="Пауза"),
    BotCommand(command="resume", description="Возобновить"),
    BotCommand(command="stop", description="Аварийная остановка"),
    BotCommand(command="help", description="Справка"),
]


class ProfitraBot:
    def __init__(self, app: ProfitRaApplication) -> None:
        self.app = app
        self.settings = app.settings
        self.bot = Bot(
            token=self.settings.telegram_bot_token,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        self.dp = Dispatcher()
        self.notifications = NotificationService(self.bot, self.settings, app.bus)
        self._poll_task: asyncio.Task[None] | None = None
        self._register()

    async def start(self) -> bool:
        if not self.settings.telegram_bot_token:
            logger.warning("Telegram bot token is not configured; bot disabled")
            return False
        if not self.settings.allowed_telegram_user_ids:
            logger.warning("Telegram allow-list is empty; bot starts in deny-all mode")
        await self.bot.set_my_commands(COMMANDS)
        await self.notifications.start()
        self._poll_task = asyncio.create_task(
            self.dp.start_polling(self.bot, allowed_updates=["message", "callback_query"])
        )
        logger.info("Telegram bot started")
        return True

    async def stop(self) -> None:
        await self.notifications.stop()
        if self._poll_task:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
        await self.bot.session.close()

    # ----------------------------------------------------------------- handlers
    def _register(self) -> None:
        @self.dp.message(Command("start"))
        async def cmd_start(message: Message) -> None:
            if not self._guard(message, "start"):
                return
            await message.answer(
                "👋 <b>PROFITRA</b> — автономная торговая платформа.\n"
                "Режим: <b>" + html.escape(self.settings.trading_mode.value) + "</b>.\n"
                "Реальные сделки заблокированы до явного разрешения владельца.\n\n"
                "Выберите раздел:", reply_markup=main_menu(),
            )

        @self.dp.message(Command("status"))
        async def cmd_status(message: Message) -> None:
            if not self._guard(message, "status"):
                return
            status = await self.app.status()
            system = status["system"]
            await message.answer(
                f"🟢 Статус: <b>{html.escape(system['status'])}</b>\n"
                f"Режим: {html.escape(system['trading_mode'])}\n"
                f"Источник данных: {html.escape(status['scanner']['active_source'])}\n"
                f"LLM: {status['ai']['llm_available']} ({html.escape(str(status['ai']['provider']))})\n"
                f"Капитал: {status['portfolio']['total_equity']:.2f} {html.escape(status['portfolio']['currency'])}\n"
                f"Сигнал: {html.escape(str(status['last_cycle'].get('opportunities', 0)))} возможностей",
            )

        @self.dp.message(Command("balance"))
        async def cmd_balance(message: Message) -> None:
            if not self._guard(message, "balance"):
                return
            s = await self.app.portfolio.state(await self.app.portfolio.latest_prices())
            await message.answer(
                f"💰 Свободно: {s.cash:.2f}\nВ позициях: {s.positions_value:.2f}\n"
                f"Всего: {s.total_equity:.2f} {html.escape(s.currency)}\n"
                f"Realized PnL: {s.realized_pnl:.2f} | Unrealized: {s.unrealized_pnl:.2f}"
            )

        @self.dp.message(Command("portfolio"))
        async def cmd_portfolio(message: Message) -> None:
            if not self._guard(message, "portfolio"):
                return
            s = await self.app.portfolio.state(await self.app.portfolio.latest_prices())
            lines = [f"📊 <b>Портфель</b> ({html.escape(s.currency)})", f"Просадка: {s.drawdown_pct:.2f}%"]
            if not s.positions:
                lines.append("Открытых позиций нет.")
            for pos in s.positions[:10]:
                lines.append(
                    f"• {html.escape(pos['symbol'])}: {pos['amount']:.6f} @ {pos['entry_price']:.4f} "
                    f"→ {pos['mark']:.4f} ({pos['unrealized_pnl']:+.2f})"
                )
            await message.answer("\n".join(lines))

        @self.dp.message(Command("markets"))
        async def cmd_markets(message: Message) -> None:
            if not self._guard(message, "markets"):
                return
            prices = await self.app.portfolio.latest_prices()
            lines = [f"🌐 Рынки (источник: {html.escape(self.app.data.active_source)})"]
            lines += [f"• {html.escape(k)}: {v:.4f}" for k, v in list(prices.items())[:12]]
            if len(prices) == 0:
                lines.append("Данных пока нет — выполняется первый скан.")
            await message.answer("\n".join(lines))

        @self.dp.message(Command("scanner"))
        async def cmd_scanner(message: Message) -> None:
            if not self._guard(message, "scanner"):
                return
            results = await self.app.scanner.scan(force=True)
            lines = [f"🔎 Сканер: возможностей — {len(results)}"]
            for o in results[:5]:
                lines.append(
                    f"• {html.escape(o.symbol)} {o.direction} score={o.score:+.2f} conf={o.confidence:.0%}"
                )
            if not results:
                lines.append("Выгодных и безопасных возможностей нет — система ожидает.")
            await message.answer("\n".join(lines))

        @self.dp.message(Command("strategies"))
        async def cmd_strategies(message: Message) -> None:
            if not self._guard(message, "strategies"):
                return
            states = await self.app.registry.states()
            lines = ["🧪 <b>Стратегии</b>"]
            for s in self.app.registry.all():
                state = states.get(s.id, {})
                lines.append(f"• {html.escape(s.name)} [{state.get('status', 'RESEARCH')}] v{s.version}")
            await message.answer("\n".join(lines))

        @self.dp.message(Command("performance"))
        async def cmd_performance(message: Message) -> None:
            if not self._guard(message, "performance"):
                return
            from profitra.backtesting.metrics import compute_metrics

            history = await self.app.portfolio.history()
            trades = await self.app.portfolio.trades()
            equity = [h["equity"] for h in history] or [float(self.settings.initial_capital)]
            metrics = compute_metrics(equity, trades)
            await message.answer(
                f"📈 Доходность: {metrics['total_return_pct']:+.2f}%\n"
                f"Просадка: {metrics['max_drawdown_pct']:.2f}%\n"
                f"Profit factor: {metrics['profit_factor']:.2f}\n"
                f"Cделок: {metrics['trade_count']} | Win rate: {metrics['win_rate']:.0%}\n"
                "Результаты Paper Trading не гарантируют результат на реальном рынке."
            )

        @self.dp.message(Command("trades"))
        async def cmd_trades(message: Message) -> None:
            if not self._guard(message, "trades"):
                return
            trades = await self.app.portfolio.trades(limit=8)
            lines = ["📜 <b>Последние сделки</b>"]
            for t in trades:
                lines.append(
                    f"• {html.escape(t['symbol'])} {t['side']} "
                    f"PnL={t['pnl']:+.2f} ({t['pnl_pct']:+.2f}%)"
                )
            if not trades:
                lines.append("Сделок пока нет.")
            await message.answer("\n".join(lines))

        @self.dp.message(Command("risk"))
        async def cmd_risk(message: Message) -> None:
            if not self._guard(message, "risk"):
                return
            limits = self.app.risk.limits
            state = await self.app.portfolio.state(await self.app.portfolio.latest_prices())
            elig = await self.app.lifecycle.live_eligibility()
            await message.answer(
                f"🛡 Риск на сделку: {limits.risk_per_trade_pct}%\n"
                f"Дневной лимит: {limits.daily_loss_pct}%\n"
                f"Макс. просадка: {limits.max_drawdown_pct}% (сейчас {state.drawdown_pct:.2f}%)\n"
                f"Плечо/маржа: запрещены\n"
                f"LIVE допуск: {'ДА' if elig['eligible'] else 'НЕТ'}",
            )

        @self.dp.message(Command("activity"))
        async def cmd_activity(message: Message) -> None:
            if not self._guard(message, "activity"):
                return
            stats = self.app.ai.stats()
            lines = [
                "🤖 <b>Активность ИИ</b>",
                f"Провайдер: {html.escape(str(stats['provider']))} / {html.escape(str(stats['model']))}",
                f"LLM доступен: {stats['llm_available']}",
                f"Запросов LLM: {stats['llm_calls']}, детерминированных: {stats['deterministic_fallbacks']}",
                f"Бюджет: {stats['budget']['requests']}/{stats['budget']['daily_request_limit']} запросов, "
                f"{stats['budget']['tokens_in'] + stats['budget']['tokens_out']}/"
                f"{stats['budget']['daily_token_limit']} токенов",
            ]
            await message.answer("\n".join(lines))

        @self.dp.message(Command("mode"))
        async def cmd_mode(message: Message) -> None:
            if not self._guard(message, "mode"):
                return
            await message.answer(
                "🧪 PAPER / SIMULATION — виртуальные деньги, реальные рыночные цены.\n"
                "Комиссия, спред, проскальзывание и частичное исполнение учитываются.\n"
                "Самообучение работает только в PAPER и не включает реальную торговлю."
            )

        @self.dp.message(Command("learning"))
        async def cmd_learning(message: Message) -> None:
            if not self._guard(message, "learning"):
                return
            report = await self.app.learner.current()
            lines = [
                "🤖 Самообучение (только PAPER)",
                f"Статус: {report.status}",
                f"Уроков: {len(report.lessons)}",
                f"Минимальная уверенность: {report.params.get('min_confidence', 0.3)}",
                "LIVE не применяется, лимиты риска не меняются.",
            ]
            for lesson in report.lessons[:5]:
                lines.append(f"• {lesson['category']}: {lesson['subject']}")
            await message.answer("\n".join(lines))

        @self.dp.message(Command("approve_live"))
        async def cmd_approve_live(message: Message) -> None:
            if not self._guard(message, "approve_live"):
                return
            parts = (message.text or "").split(maxsplit=1)
            if len(parts) < 2 or parts[1].strip().upper() != "I ACCEPT LIVE RISK":
                await message.answer("Подтвердите: /approve_live I ACCEPT LIVE RISK")
                return
            await self.app.lifecycle.approve_live(user_id=message.from_user.id)  # type: ignore[union-attr]
            await audit_command(message.from_user.id, "approve_live")  # type: ignore[union-attr]
            await message.answer("Одобрение LIVE сохранено. Торговля не включена автоматически.")

        @self.dp.message(Command("pause"))
        async def cmd_pause(message: Message) -> None:
            if not self._owner(message, "pause"):
                return
            await self.app.lifecycle.pause("telegram operator request")
            await audit_command(message.from_user.id, "pause")
            await message.answer("⏸ Новые торговые операции приостановлены.")

        @self.dp.message(Command("resume"))
        async def cmd_resume(message: Message) -> None:
            if not self._owner(message, "resume"):
                return
            try:
                await self.app.lifecycle.resume()
                await audit_command(message.from_user.id, "resume")
                await message.answer("▶️ Работа возобновлена (в пределах Risk Manager).")
            except ProfitRaError as exc:
                await message.answer(f"Невозможно возобновить: {html.escape(exc.message)}")

        @self.dp.message(Command("stop"))
        async def cmd_stop(message: Message) -> None:
            if not self._owner(message, "stop"):
                return
            await self.app.lifecycle.emergency_stop("telegram emergency stop")
            await audit_command(message.from_user.id, "emergency_stop")
            await message.answer("🛑 Аварийная остановка активирована. Открытые позиции не закрываются автоматически.")

        @self.dp.message(Command("help"))
        async def cmd_help(message: Message) -> None:
            if not self._guard(message, "help"):
                return
            await message.answer(
                "Команды: /status /balance /portfolio /markets /scanner /strategies "
                "/performance /trades /risk /activity /learning /mode /pause /resume /stop /help\n\n"
                "Система не обещает прибыль. При отсутствии безопасных возможностей она ожидает."
            )

        @self.dp.callback_query(F.data.startswith("menu:"))
        async def on_menu(callback: CallbackQuery) -> None:
            if not self._owner_callback(callback, "menu"):
                return
            section = callback.data.split(":", 1)[1]  # type: ignore[union-attr]
            command = {
                "dashboard": "status", "portfolio": "portfolio", "markets": "markets",
                "scanner": "scanner", "activity": "activity", "strategies": "strategies",
                "risk": "risk", "trades": "trades", "performance": "performance",
                "settings": "activity", "stop": "stop",
            }.get(section, "status")
            await callback.answer()
            handler = {
                "status": cmd_status, "portfolio": cmd_portfolio, "markets": cmd_markets,
                "scanner": cmd_scanner, "activity": cmd_activity, "strategies": cmd_strategies,
                "risk": cmd_risk, "trades": cmd_trades, "performance": cmd_performance,
                "stop": cmd_stop,
            }[command]
            await handler(callback.message)  # type: ignore[arg-type]

        @self.dp.message(F.text.startswith("/"))
        async def unknown(message: Message) -> None:
            if self._guard(message, "unknown"):
                await message.answer("Неизвестная команда. Используйте /help.")

    # ----------------------------------------------------------------- helpers
    def _guard(self, message: Message, action: str) -> bool:
        user = message.from_user
        if not is_owner(user.id if user else None, self.settings):
            logger.warning("unauthorized telegram command", extra={"action": action})
            return False
        return True

    def _owner(self, message: Message, action: str) -> bool:
        ok = self._guard(message, action)
        if ok:
            asyncio.create_task(audit_command(message.from_user.id, action))  # type: ignore[union-attr]
        return ok

    def _owner_callback(self, callback: CallbackQuery, action: str) -> bool:
        user = callback.from_user
        return is_owner(user.id if user else None, self.settings)
