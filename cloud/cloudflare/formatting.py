"""Minimal, predictable Telegram interface for PROFITRA.

Pure formatting helpers — no network, no trading logic. Every answer states the
mode explicitly so virtual PAPER results are never confused with real money.
"""

from __future__ import annotations

from typing import Any

MODE_LINE = "🧪 PAPER · виртуальные деньги · реальные рыночные цены"

KEYBOARD = [
    [("📊 Статус", "/status"), ("💰 Баланс", "/balance")],
    [("📈 Портфель", "/portfolio"), ("🌐 Рынки", "/markets")],
    [("🔎 Сканер", "/scanner"), ("⚗️ Стратегии", "/strategies")],
    [("🤖 Обучение", "/learning"), ("🛡 Риск", "/risk")],
    [("📜 Сделки", "/trades"), ("ℹ️ Помощь", "/help")],
]


def main_keyboard() -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": text, "callback_data": f"menu:{command}"} for text, command in row]
            for row in KEYBOARD
        ]
    }


def _fmt(value: Any, digits: int = 2) -> str:
    try:
        return f"{float(value):,.{digits}f}".replace(",", " ")
    except (TypeError, ValueError):
        return "—"


def handle_command(
    text: str, payload: dict[str, Any], *, allowed: bool
) -> tuple[str, str | None, dict[str, Any] | None]:
    """Return (reply, optional queued command, optional keyboard)."""
    command = (text or "").strip().split()[0].lower().split("@")[0] if text else ""

    if not allowed:
        return "Доступ только для владельца. Ваш ID не в списке разрешённых.", None, None

    status = payload.get("system/status") or {}
    system = status.get("system") or {}
    portfolio = payload.get("portfolio") or {}
    cycle = (payload.get("meta") or {}).get("cycle") or {}
    opportunities = payload.get("markets/opportunities") or []
    learning = payload.get("learning/status") or {}

    if command in ("/start", "/help"):
        return (
            "<b>PROFITRA</b>\n"
            + MODE_LINE + "\n\n"
            "Что доступно:\n"
            "• статус, баланс и портфель\n"
            "• реальные котировки и сканер возможностей\n"
            "• стратегии, риск и журнал сделок\n"
            "• самообучение на PAPER-сделках\n\n"
            "Команды: /status /balance /portfolio /markets /scanner /strategies "
            "/learning /risk /trades /pause /resume /stop\n"
            "Реальные сделки заблокированы.",
            None,
            main_keyboard(),
        )

    if command == "/mode":
        return (
            "<b>Режим симуляции</b>\n"
            + MODE_LINE + "\n\n"
            "Бот анализирует настоящий рынок, но открывает и закрывает сделки "
            "виртуально. Учитываются комиссия, спред, проскальзывание и "
            "частичное исполнение. Открытых позиций и PnL — реальных денег нет.\n\n"
            "На этом режиме система учится на собственных ошибках и сохраняет "
            "уроки. Перенос опыта в реальную торговлю требует отдельного "
            "разрешения и 30 дней PAPER — бот не делает этого сам.",
            None,
            None,
        )

    if command == "/status":
        return (
            "<b>Статус</b>\n" + MODE_LINE + "\n\n"
            f"Состояние: {system.get('status', '—')}\n"
            f"Новые ордера: {'разрешены' if system.get('can_trade') else 'заблокированы'}\n"
            f"Источник данных: {(status.get('scanner') or {}).get('active_source', '—')}\n"
            f"Капитал: {_fmt(portfolio.get('total_equity'))} {portfolio.get('currency', '')}\n"
            f"В последнем цикле: возможностей {cycle.get('opportunities', 0)}, "
            f"сделок {cycle.get('submitted', 0)}, блокировок {cycle.get('blocked', 0)}",
            None,
            main_keyboard(),
        )

    if command == "/balance":
        return (
            "<b>Баланс</b>\n" + MODE_LINE + "\n\n"
            f"Свободно: {_fmt(portfolio.get('cash'))}\n"
            f"В позициях: {_fmt(portfolio.get('positions_value'))}\n"
            f"Всего: {_fmt(portfolio.get('total_equity'))} {portfolio.get('currency', '')}\n"
            f"PnL: {_fmt(portfolio.get('realized_pnl'))} (реализованный) / "
            f"{_fmt(portfolio.get('unrealized_pnl'))} (текущий)",
            None,
            None,
        )

    if command == "/portfolio":
        lines = ["<b>Портфель</b>", MODE_LINE, ""]
        positions = portfolio.get("positions") or []
        if not positions:
            lines.append("Открытых позиций нет. Ожидание — нормальное состояние.")
        for p in positions[:8]:
            lines.append(
                f"• {p.get('symbol')}: {_fmt(p.get('amount'), 6)} @ {_fmt(p.get('entry_price'), 4)} "
                f"→ {_fmt(p.get('mark'), 4)} ({_fmt(p.get('unrealized_pnl'))})"
            )
        lines += ["", f"Просадка: {_fmt(portfolio.get('drawdown_pct'))}%"]
        return "\n".join(lines), None, None

    if command == "/markets":
        prices = payload.get("markets/prices") or {}
        lines = ["<b>Рынки</b>", MODE_LINE, ""]
        lines += [f"• {symbol}: {_fmt(price, 6)}" for symbol, price in list(prices.items())[:10]]
        if not prices:
            lines.append("Данных пока нет — ждём следующий цикл.")
        return "\n".join(lines), None, None

    if command == "/scanner":
        lines = ["<b>Сканер</b>", MODE_LINE, "", f"Возможностей: {len(opportunities)}"]
        for o in opportunities[:5]:
            lines.append(
                f"• {o.get('symbol')} {o.get('direction')} "
                f"оценка {_fmt(o.get('score'), 3)}, уверенность {_fmt(float(o.get('confidence') or 0) * 100, 0)}%"
            )
        if not opportunities:
            lines.append("Безопасных возможностей нет — система не торгует просто ради активности.")
        return "\n".join(lines), None, "scan"

    if command == "/strategies":
        items = payload.get("strategies") or []
        lines = ["<b>Стратегии</b>", MODE_LINE, ""]
        lines += [
            f"• {s.get('name', s.get('id'))} — {s.get('status', 'RESEARCH')} v{s.get('version', '?')}"
            for s in items[:10]
        ] or ["Стратегии ещё не загружены."]
        return "\n".join(lines), None, None

    if command == "/learning":
        lessons = payload.get("learning/lessons") or []
        lines = [
            "<b>Самообучение</b>",
            "Только PAPER. RISK-лимиты не меняются.",
            "",
            f"Статус: {learning.get('status', '—')}",
            f"Уроков: {learning.get('lessons', 0)}",
        ]
        for item in lessons[:5]:
            ev = item.get("evidence") or {}
            lines.append(
                f"• {item.get('category')}: {item.get('subject')} "
                f"(проб {ev.get('sample', 0)}, винрейт {_fmt(float(ev.get('win_rate', 0)) * 100, 0)}%)"
            )
        if not lessons:
            lines.append("Пока нет устойчивых отрицательных паттернов — данных недостаточно.")
        lines += ["", "Уроки влияют только на PAPER-решения. В LIVE не применяются."]
        return "\n".join(lines), None, None

    if command == "/performance":
        metrics = payload.get("portfolio/performance") or {}
        return (
            "<b>Результаты</b>\n" + MODE_LINE + "\n\n"
            f"Доходность: {_fmt(metrics.get('total_return_pct'))}%\n"
            f"Просадка: {_fmt(metrics.get('max_drawdown_pct'))}%\n"
            f"Profit factor: {_fmt(metrics.get('profit_factor'))}\n"
            f"Сделок: {_fmt(metrics.get('trade_count'), 0)}\n\n"
            "Результаты PAPER не гарантируют результат на реальном рынке.",
            None,
            None,
        )

    if command == "/trades":
        trades = payload.get("portfolio/trades") or []
        lines = ["<b>Сделки</b>", MODE_LINE, ""]
        for t in trades[:8]:
            lines.append(
                f"• {t.get('symbol')}: {_fmt(t.get('pnl'))} ({_fmt(t.get('pnl_pct'))}%)"
            )
        if not trades:
            lines.append("Закрытых сделок пока нет.")
        return "\n".join(lines), None, None

    if command == "/risk":
        limits = payload.get("risk/limits") or {}
        state = payload.get("risk/status") or {}
        return (
            "<b>Риск</b>\n\n"
            f"Риск на сделку: {limits.get('risk_per_trade_pct', '—')}%\n"
            f"Дневной лимит: {limits.get('daily_loss_pct', '—')}%\n"
            f"Макс. просадка: {limits.get('max_drawdown_pct', '—')}%\n"
            f"Плечо и маржа: запрещены\n"
            f"Новые ордера: {'да' if state.get('can_trade') else 'нет'}\n"
            f"LIVE допуск: {'да' if (state.get('eligibility') or {}).get('eligible') else 'нет'}",
            None,
            None,
        )

    if command == "/activity":
        items = payload.get("ai/activity") or []
        lines = ["<b>Активность</b>", ""]
        lines += [f"• {a.get('module')}: {a.get('action')}" for a in items[:8]]
        if not items:
            lines.append("Активности пока нет.")
        return "\n".join(lines), None, None

    if command == "/pause":
        return "Пауза принята. Применится в ближайшем цикле (до 30 мин).", "pause", None
    if command == "/resume":
        return "Возобновление принято. Применится после проверки модулей.", "resume", None
    if command == "/stop":
        return (
            "🛑 Аварийная остановка принята. Применится в ближайшем цикле. "
            "Открытые позиции не закрываются автоматически.",
            "stop",
            None,
        )

    return "Неизвестная команда. Нажмите /help или кнопку ниже.", None, main_keyboard()
