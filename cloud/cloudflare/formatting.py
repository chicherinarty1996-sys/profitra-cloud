"""Pure formatting helpers for the Telegram Worker (testable without Cloudflare)."""

from __future__ import annotations

from typing import Any


def _fmt(value: Any, digits: int = 2) -> str:
    try:
        return f"{float(value):,.{digits}f}".replace(",", " ")
    except (TypeError, ValueError):
        return "—"


def handle_command(text: str, payload: dict[str, Any], *, allowed: bool) -> tuple[str, str | None]:
    """Return (reply text, optional command to enqueue for the next Actions run)."""
    command = (text or "").strip().split()[0].lower().split("@")[0] if text else ""

    if not allowed:
        return "Доступ запрещён: ваш user ID не в списке владельцев.", None

    status = payload.get("system/status") or {}
    system = status.get("system") or {}
    portfolio = payload.get("portfolio") or {}
    cycle = (payload.get("meta") or {}).get("cycle") or {}
    opportunities = payload.get("markets/opportunities") or []

    if command in ("/start", "/help"):
        return (
            "PROFITRA — автономная платформа (режим PAPER).\n"
            "Команды: /status /balance /portfolio /markets /scanner /strategies "
            "/performance /trades /risk /activity /pause /resume /stop /help\n"
            "Реальные сделки заблокированы до явного разрешения владельца.\n"
            "Обновление данных: раз в 30 минут (плановая задача в облаке).",
            None,
        )
    if command == "/status":
        return (
            f"Статус: {system.get('status', '—')}\n"
            f"Режим: {system.get('trading_mode', '—')}\n"
            f"Источник данных: {(status.get('scanner') or {}).get('active_source', '—')}\n"
            f"Капитал: {_fmt(portfolio.get('total_equity'))} {portfolio.get('currency', '')}\n"
            f"Возможностей в последнем цикле: {cycle.get('opportunities', 0)}\n"
            f"Сделок отклонено риском: {cycle.get('blocked', 0)}",
            None,
        )
    if command == "/balance":
        return (
            f"Свободно: {_fmt(portfolio.get('cash'))}\n"
            f"В позициях: {_fmt(portfolio.get('positions_value'))}\n"
            f"Всего: {_fmt(portfolio.get('total_equity'))} {portfolio.get('currency', '')}\n"
            f"Реализованный PnL: {_fmt(portfolio.get('realized_pnl'))}\n"
            f"Нереализованный PnL: {_fmt(portfolio.get('unrealized_pnl'))}",
            None,
        )
    if command == "/portfolio":
        lines = [f"Портфель ({portfolio.get('currency', '')}), просадка {_fmt(portfolio.get('drawdown_pct'))}%"]
        positions = portfolio.get("positions") or []
        if not positions:
            lines.append("Открытых позиций нет.")
        for p in positions[:8]:
            lines.append(
                f"• {p.get('symbol')}: {_fmt(p.get('amount'), 6)} @ {_fmt(p.get('entry_price'), 4)} "
                f"→ {_fmt(p.get('mark'), 4)} ({_fmt(p.get('unrealized_pnl'))})"
            )
        return "\n".join(lines), None
    if command == "/markets":
        prices = payload.get("markets/prices") or {}
        lines = ["Последние цены (публичные данные бирж):"]
        lines += [f"• {symbol}: {_fmt(price, 6)}" for symbol, price in list(prices.items())[:10]]
        if not prices:
            lines.append("Данных пока нет — ожидаем следующий цикл.")
        return "\n".join(lines), None
    if command == "/scanner":
        lines = [f"Возможностей: {len(opportunities)}"]
        for o in opportunities[:5]:
            lines.append(
                f"• {o.get('symbol')} {o.get('direction')} score={_fmt(o.get('score'), 3)} "
                f"conf={_fmt(float(o.get('confidence') or 0) * 100, 0)}%"
            )
        if not opportunities:
            lines.append("Безопасных возможностей нет — система ожидает. Это нормально.")
        return "\n".join(lines), "scan"
    if command == "/strategies":
        items = payload.get("strategies") or []
        return "\n".join(
            [f"{s.get('name', s.get('id'))} [{s.get('status', 'RESEARCH')}] v{s.get('version', '?')}"
             for s in items[:10]] or ["Стратегии ещё не загружены."]
        ), None
    if command == "/performance":
        metrics = payload.get("portfolio/performance") or {}
        return (
            f"Доходность: {_fmt(metrics.get('total_return_pct'))}%\n"
            f"Просадка: {_fmt(metrics.get('max_drawdown_pct'))}%\n"
            f"Profit factor: {_fmt(metrics.get('profit_factor'))}\n"
            f"Сделок: {_fmt(metrics.get('trade_count'), 0)}\n"
            "Результаты Paper Trading не гарантируют результат на реальном рынке.",
            None,
        )
    if command == "/trades":
        trades = payload.get("portfolio/trades") or []
        lines = ["Последние сделки:"]
        for t in trades[:6]:
            lines.append(f"• {t.get('symbol')} PnL={_fmt(t.get('pnl'))} ({_fmt(t.get('pnl_pct'))}%)")
        if not trades:
            lines.append("Сделок пока нет.")
        return "\n".join(lines), None
    if command == "/risk":
        limits = payload.get("risk/limits") or {}
        status = payload.get("risk/status") or {}
        return (
            f"Риск на сделку: {limits.get('risk_per_trade_pct', '—')}%\n"
            f"Дневной лимит: {limits.get('daily_loss_pct', '—')}%\n"
            f"Макс. просадка: {limits.get('max_drawdown_pct', '—')}%\n"
            f"Плечо/маржа: запрещены\n"
            f"Новые ордера: {'разрешены' if status.get('can_trade') else 'заблокированы'}\n"
            f"LIVE допуск: {'да' if (status.get('eligibility') or {}).get('eligible') else 'нет'}",
            None,
        )
    if command == "/activity":
        items = payload.get("ai/activity") or []
        lines = ["Последняя активность модулей:"]
        lines += [f"• {a.get('module')}: {a.get('action')} [{a.get('status')}]" for a in items[:6]]
        if not items:
            lines.append("Активности пока нет.")
        return "\n".join(lines), None
    if command == "/pause":
        return "Пауза принята. Будет применена в ближайшем облачном цикле (до 30 мин).", "pause"
    if command == "/resume":
        return "Возобновление принято. Будет применено после проверки модулей.", "resume"
    if command == "/stop":
        return (
            "🛑 Аварийная остановка принята. Применится в ближайшем цикле. "
            "Открытые позиции не закрываются автоматически.",
            "stop",
        )
    return "Неизвестная команда. Используйте /help.", None
