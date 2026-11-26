"""Owner-requested reset of PAPER trading history and capital."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete

from profitra.config import Settings, get_settings
from profitra.db.base import session_scope
from profitra.db.models import (
    AIActivity,
    AIDecision,
    LearningLesson,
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
    RiskEvent, AIDecision, AIActivity, LearningLesson,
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
