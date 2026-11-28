"""Minimal, predictable Telegram interface for PROFITRA.

Pure formatting helpers — no network, no trading logic. Every answer states the
mode explicitly so virtual PAPER results are never confused with real money.
"""

from __future__ import annotations

import json
from typing import Any

MODE_LINE = "🧪 PAPER · виртуальные деньги · реальные рыночные цены"

KEYBOARD = [
    [("🔁 Режим", "/mode"), ("📊 Статус", "/status")],
    [("💰 Баланс", "/balance"), ("📈 Портфель", "/portfolio")],
]


BOTTOM_LABELS: dict[str, str] = {
    "📊 Статус": "/status",
    "💰 Баланс": "/balance",
    "📈 Портфель": "/portfolio",
    "🔁 Режим": "/mode",
}


def bottom_keyboard() -> dict[str, Any]:
    """Persistent reply keyboard pinned at the bottom of the chat."""
    items = list(BOTTOM_LABELS)
    return {
        "keyboard": [items[:2], items[2:]],
        "resize_keyboard": True,
        "persistent": True,
        "one_time_keyboard": False,
    }


def command_from_text(text: str) -> str:
    """Bottom buttons send their label as plain text — map it to a command."""
    stripped = (text or "").strip()
    if stripped.startswith("/"):
        return stripped
    return BOTTOM_LABELS.get(stripped, stripped)


def main_keyboard() -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": text, "callback_data": f"menu:{command}"} for text, command in row]
            for row in KEYBOARD
        ]
    }


def work_state(system: dict[str, Any]) -> str:
    """One human-readable line: is the bot actually working right now?"""
    state = str(system.get("status") or "").upper()
    if state == "PAUSED" or (state == "RUNNING" and not system.get("can_trade", True)):
        return "⏸ Пауза"
    if state in ("STOPPED", "EMERGENCY_STOP", "HALTED"):
        return "🛑 Остановлен"
    return "🟢 Работает"


def learning_keyboard(promoted: bool) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": "🧠 Перенести урок в LIVE" + (" ✓" if promoted else ""),
              "callback_data": "learning:promote"}],
            [{"text": "« Меню", "callback_data": "menu:/help"}],
        ]
    }


def portfolio_keyboard(positions: list[dict[str, Any]]) -> dict[str, Any]:
    rows = [
        [{"text": f"📉 Продать {p.get('symbol', '—')}", "callback_data": f"sell:{p.get('id', '')}"}]
        for p in positions[:8]
    ]
    rows.append([{"text": "« Меню", "callback_data": "menu:/help"}])
    return {"inline_keyboard": rows}


def mode_keyboard(mode: str, promoted: bool) -> dict[str, Any]:
    rows = [
        [
            {"text": "🧪 Симуляция PAPER" + (" ✓" if mode == "PAPER" else ""), "callback_data": "mode:paper"},
            {"text": "💵 Реальная торговля" + (" ✓" if mode == "LIVE" else ""), "callback_data": "mode:live"},
        ],
        [{"text": "📚 Обучение", "callback_data": "menu:/learning"}],
        [{"text": "⏸ Пауза", "callback_data": "menu:/pause"},
         {"text": "▶ Возобновить", "callback_data": "menu:/resume"}],
        [{"text": "« Меню", "callback_data": "menu:/help"}],
    ]
    return {"inline_keyboard": rows}


def format_trade_event(event: dict[str, Any]) -> str:
    """Human-readable trade report pushed proactively by the Worker cron."""
    symbol = event.get("symbol", "—")
    amount = float(event.get("amount") or 0)
    price = float(event.get("price") or 0)
    fee = float(event.get("fee") or 0)
    if event.get("kind") == "BUY":
        return (
            "📈 <b>Покупка</b> · PAPER\n"
            f"Инструмент: {symbol}\n"
            f"Количество: {_fmt(amount, 6)}\n"
            f"Цена: {_fmt(price, 4)}\n"
            f"Комиссия: {_fmt(fee, 4)}"
        )
    if event.get("kind") == "SELL":
        return (
            "📉 <b>Продажа</b> · PAPER\n"
            f"Инструмент: {symbol}\n"
            f"Количество: {_fmt(amount, 6)}\n"
            f"Цена: {_fmt(price, 4)}\n"
            f"Комиссия: {_fmt(fee, 4)}"
        )
    pnl = float(event.get("pnl") or 0)
    extra = event.get("payload") or {}
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except (ValueError, TypeError):
            extra = {}
    entry = float(extra.get("entry_price") or 0)
    pnl_pct = float(extra.get("pnl_pct") or 0)
    sign = "+" if pnl >= 0 else ""
    return (
        "📉 <b>Продажа</b> · PAPER\n"
        f"Инструмент: {symbol}\n"
        f"Количество: {_fmt(amount, 6)}\n"
        f"Цена входа: {_fmt(entry, 4)}\n"
        f"Цена выхода: {_fmt(price, 4)}\n"
        f"Комиссия: {_fmt(fee, 4)}\n"
        f"Результат: <b>{sign}{_fmt(pnl)}</b> ({sign}{_fmt(pnl_pct)}%)"
    )


def _fmt(value: Any, digits: int = 2) -> str:
    try:
        return f"{float(value):,.{digits}f}".replace(",", " ")
    except (TypeError, ValueError):
        return "—"


def handle_command(
    text: str, payload: dict[str, Any], *, allowed: bool
) -> tuple[str, str | None, dict[str, Any] | None]:
    """Return (reply, optional queued command, optional keyboard)."""
    parts = (text or "").strip().split(maxsplit=1)
    command = parts[0].lower().split("@")[0] if parts else ""
    command_args = parts[1].strip() if len(parts) > 1 else ""

    if not allowed:
        return "Доступ только для владельца. Ваш ID не в списке разрешённых.", None, None

    status = payload.get("system/status") or {}
    system = status.get("system") or {}
    portfolio = payload.get("portfolio") or {}
    cycle = (payload.get("meta") or {}).get("cycle") or {}
    learning = payload.get("learning/status") or {}
    mode_info = payload.get("system/mode") or {}
    current_mode = str(mode_info.get("mode") or "PAPER")
    promoted = bool(mode_info.get("live_learning_promotion"))
    eligibility = mode_info.get("eligibility") or {}
    failed_gates = [k for k, v in eligibility.items() if k != "eligible" and not v]

    if command in ("/start", "/help"):
        return (
            "<b>PROFITRA</b>\n"
            + ("🧪 PAPER · виртуальные деньги · реальные цены" if current_mode == "PAPER"
               else "💵 LIVE · реальная торговля")
            + "\n\n"
            "4 кнопки внизу — всё, что нужно: статус, баланс, портфель и режим.",
            None,
            main_keyboard(),
        )

    if command == "/mode":
        return (
            "<b>Режим работы</b>\n\n"
            f"Сейчас: <b>{current_mode}</b> · {work_state(system)}\n"
            f"Уроков: {len(payload.get('learning/lessons') or [])} · "
            f"в LIVE: {'да' if promoted else 'нет'}\n\n"
            "🧪 <b>PAPER</b> — виртуальные деньги на реальном рынке. Комиссия, "
            "спред и проскальзывание учитываются.\n"
            "💵 <b>LIVE</b> — реальные сделки. Доступен только после выполнения всех ворот.\n\n"
            "Закрытые ворота: "
            + (", ".join(failed_gates) if failed_gates and not eligibility.get("eligible") else "нет")
            + "\nБез ключей биржи реальные ордера будут отклонены.",
            None,
            mode_keyboard(current_mode, promoted),
        )

    if command == "/status":
        return (
            "<b>Статус</b>\n" + MODE_LINE + "\n\n"
            f"Состояние: <b>{work_state(system)}</b>\n"
            f"Новые ордера: {'разрешены' if system.get('can_trade') else 'заблокированы'}\n"
            f"Капитал: {_fmt(portfolio.get('total_equity'))} {portfolio.get('currency', '')}\n"
            f"В последнем цикле: возможностей {cycle.get('opportunities', 0)}, "
            f"сделок {cycle.get('submitted', 0)}, блокировок {cycle.get('blocked', 0)}",
            None,
            None,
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
        return "\n".join(lines), None, portfolio_keyboard(positions)

    if command == "/learning":
        lessons = payload.get("learning/lessons") or []
        lines = [
            "<b>Самообучение</b>",
            "Уроки из PAPER. RISK-лимиты не меняются.",
            "",
            f"Статус: {learning.get('status', '—')}",
            f"Уроков: {learning.get('lessons', 0)}",
            f"В LIVE применяются: {'ДА' if promoted else 'НЕТ'}",
        ]
        for item in lessons[:5]:
            ev = item.get("evidence") or {}
            lines.append(
                f"• {item.get('category')}: {item.get('subject')} "
                f"(проб {ev.get('sample', 0)}, винрейт {_fmt(float(ev.get('win_rate', 0)) * 100, 0)}%)"
            )
        if not lessons:
            lines.append("Пока нет устойчивых отрицательных паттернов — данных недостаточно.")
        lines += [
            "",
            "Перенос в LIVE доступен только при открытых воротах и вашем подтверждении.",
        ]
        return "\n".join(lines), None, learning_keyboard(promoted)

    if command == "/approve_live":
        if command_args.upper() != "I ACCEPT LIVE RISK":
            return (
                "Подтвердите намерение: /approve_live I ACCEPT LIVE RISK",
                None, None,
            )
        return (
            "✅ Одобрение LIVE принято в очередь. Оно не включает торговлю само — "
            "все ворота и флаги должны быть открыты отдельно.",
            "approve_live", None,
        )

    if command == "/pause":
        return "Пауза принята. Применится в ближайшем цикле (до 10 мин).", "pause", None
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
