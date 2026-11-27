"""Paper-state maintenance: resets and bounded candle retention."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete

from profitra.config import Settings, get_settings
from profitra.db.base import session_scope
from profitra.db.models import (
    ActivityLog,
    LearningLesson,
    MarketCandle,
    PaperOrder,
    PortfolioSnapshot,
    Position,
    RiskEvent,
    Trade,
)
from profitra.db.repositories import SettingsRepository
from profitra.learning.learner import DEFAULT_PARAMS

RESET_MODELS = (
    Position, Trade, PaperOrder, PortfolioSnapshot,
    RiskEvent, ActivityLog, LearningLesson,
)


async def reset_paper_state(new_capital: float | None = None) -> dict[str, Any]:
    """Delete all simulated activity and start from a fresh cash balance."""
    settings: Settings = get_settings()
    capital = float(new_capital if new_capital is not None else settings.initial_capital)
    if capital <= 0:
        raise ValueError("new capital must be positive")
    removed: dict[str, int] = {}
    async with session_scope() as session:
        for model in RESET_MODELS:
            result = await session.execute(delete(model))
            removed[model.__tablename__] = int(result.rowcount or 0)
        repo = SettingsRepository(session)
        await repo.set("portfolio_cash_v1", round(capital, 6))
        await repo.set("paper_learning_params_v1", dict(DEFAULT_PARAMS))
        await repo.set("runtime_trading_mode", "PAPER")
        await repo.set("live_learning_promotion", False)
    return {
        "mode": "PAPER", "new_capital": capital,
        "currency": settings.quote_currency, "removed": removed,
    }


async def prune_old_candles(days: int = 14) -> int:
    """Keep the free Postgres tier from filling up with hourly candles."""
    cutoff = datetime.now(UTC) - timedelta(days=days)
    async with session_scope() as session:
        result = await session.execute(
            delete(MarketCandle).where(MarketCandle.open_time < cutoff)
        )
        return int(result.rowcount or 0)
