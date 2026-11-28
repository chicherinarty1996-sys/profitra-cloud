"""Self-learning: evidence from PAPER trades, PAPER-only adjustments, LIVE lock."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from profitra.config import Settings, TradingMode
from profitra.core.events import EventBus
from profitra.core.utils import utcnow
from profitra.db.base import session_scope
from profitra.db.models import LearningLesson, Trade
from profitra.learning.learner import (
    DEFAULT_PARAMS,
    LESSON_MAX_AGE_DAYS,
    MIN_SAMPLE,
    PerformanceLearner,
)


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


async def _add_trades(count: int, **overrides) -> None:
    async with session_scope() as session:
        for i in range(count):
            session.add(await _closed_trade(i, **overrides))


def test_learning_requires_a_real_sample():
    assert MIN_SAMPLE == 30
    assert LESSON_MAX_AGE_DAYS > 0


def test_lesson_staleness_rules():
    now = datetime.now(UTC)
    fresh = {"last_support_cycle": 1, "verified_at": now.isoformat()}
    assert PerformanceLearner._is_stale(fresh, 3, now) is False  # still inside grace period
    assert PerformanceLearner._is_stale(fresh, 4, now) is True  # 3 cycles without support

    old = {
        "last_support_cycle": 99,
        "verified_at": (now - timedelta(days=LESSON_MAX_AGE_DAYS + 1)).isoformat(),
    }
    assert PerformanceLearner._is_stale(old, 100, now) is True
    assert PerformanceLearner._is_stale({"verified_at": now.isoformat()}, 10, now) is False
    assert PerformanceLearner._is_stale({}, 10, now) is True  # unknown provenance


async def test_learner_creates_lessons_and_paper_only_params(isolated_database, bus: EventBus):
    await _add_trades(MIN_SAMPLE)

    learner = PerformanceLearner(isolated_database, bus)
    report = await learner.run()
    assert report.status == "ACTIVE"
    assert report.trades_analysed == MIN_SAMPLE
    categories = {item["category"] for item in report.lessons}
    assert {"strategy", "confidence", "spread"}.issubset(categories)
    assert report.params["min_confidence"] >= 0.5
    assert report.params["strategy_weights"]["bad_strategy"] == 0.5
    assert report.params["lessons_count"] == len(report.lessons)
    assert all(item["evidence"]["sample"] >= MIN_SAMPLE for item in report.lessons)

    current = await learner.current()
    assert current.lessons == report.lessons
    assert current.as_dict()["live_applies"] is False


async def test_learner_ignores_five_trade_noise(isolated_database, bus: EventBus):
    await _add_trades(5)

    learner = PerformanceLearner(isolated_database, bus)
    report = await learner.run()
    assert report.status == "INSUFFICIENT_DATA"
    assert report.trades_analysed == 5
    assert report.lessons == []
    assert report.params["strategy_weights"] == {}
    assert report.params["min_confidence"] == DEFAULT_PARAMS["min_confidence"]
    async with session_scope() as session:
        rows = (await session.scalars(select(LearningLesson))).all()
    assert rows == []


async def test_learner_expires_lessons_with_stale_evidence(isolated_database, bus: EventBus):
    await _add_trades(MIN_SAMPLE)
    learner = PerformanceLearner(isolated_database, bus)
    first = await learner.run()
    assert first.status == "ACTIVE"
    assert first.params["strategy_weights"]["bad_strategy"] == 0.5

    # All evidence is now older than the rolling window: no supporting trades.
    stale = utcnow() - timedelta(days=LESSON_MAX_AGE_DAYS + 1)
    async with session_scope() as session:
        trades = (await session.scalars(select(Trade))).all()
        for trade in trades:
            trade.closed_at = stale

    second = await learner.run()
    assert second.status == "INSUFFICIENT_DATA"
    assert second.lessons == []
    assert second.params["strategy_weights"] == {}
    assert second.params["lessons_count"] == 0
    assert second.as_dict()["live_applies"] is False

    async with session_scope() as session:
        rows = (await session.scalars(select(LearningLesson))).all()
        assert rows
        assert all(row.status == "EXPIRED" for row in rows)
        assert all(
            row.evidence["deactivation_reason"] == "insufficient_sample" for row in rows
        )

    current = await learner.current()
    assert current.status == "INSUFFICIENT_DATA"


async def test_learner_is_disabled_outside_paper():
    settings = Settings(trading_mode=TradingMode.LIVE)
    report = await PerformanceLearner(settings, EventBus()).run()
    assert report.status == "DISABLED_OUTSIDE_PAPER"
    assert report.lessons == []
