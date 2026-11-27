"""Self-learning: evidence from PAPER trades, PAPER-only adjustments, LIVE lock."""

from __future__ import annotations

from profitra.config import Settings, TradingMode
from profitra.core.events import EventBus
from profitra.core.utils import utcnow
from profitra.db.base import session_scope
from profitra.db.models import Trade
from profitra.learning.learner import PerformanceLearner


async def _closed_trade(index: int, **overrides) -> Trade:
    now = utcnow()
    data = {
        "id": f"lesson-trade-{index}", "mode": "PAPER", "instrument": "BTC/USDT",
        "side": "BUY", "amount": 0.01, "entry_price": 100.0, "exit_price": 99.0,
        "entry_fee": 0.01, "exit_fee": 0.01, "pnl": -1.0, "pnl_pct": -1.0,
        "opened_at": now, "closed_at": now,
        "entry_reason": {"strategy_id": "bad_strategy", "confidence": 0.2, "spread_pct": 1.2, "atr_pct": 4.0},
    }
    data.update(overrides)
    return Trade(**data)


async def test_learner_creates_lessons_and_paper_only_params(isolated_database, bus: EventBus):
    async with session_scope() as session:
        for i in range(6):
            session.add(await _closed_trade(i))

    learner = PerformanceLearner(isolated_database, bus)
    report = await learner.run()
    assert report.status == "ACTIVE"
    assert report.trades_analysed == 6
    categories = {item["category"] for item in report.lessons}
    assert {"strategy", "confidence", "spread"}.issubset(categories)
    assert report.params["min_confidence"] >= 0.5
    assert report.params["strategy_weights"]["bad_strategy"] == 0.5
    assert report.params["lessons_count"] == len(report.lessons)

    current = await learner.current()
    assert current.lessons == report.lessons
    assert current.as_dict()["live_applies"] is False


async def test_learner_is_disabled_outside_paper():
    settings = Settings(trading_mode=TradingMode.LIVE)
    report = await PerformanceLearner(settings, EventBus()).run()
    assert report.status == "DISABLED_OUTSIDE_PAPER"
    assert report.lessons == []
