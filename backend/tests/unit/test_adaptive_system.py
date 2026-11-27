"""ATR sizing, adaptive risk budget and pair Z-Score."""

from __future__ import annotations

from profitra.config import Settings, get_settings
from profitra.core.utils import utcnow
from profitra.risk.limits import RiskLimits
from profitra.risk.sizing import atr_position_size
from profitra.strategies.pairs import PairAnalyzer
from tests.conftest import make_candles


def test_risk_regimes_and_adaptive_budget(isolated_database):
    settings = get_settings()
    limits = RiskLimits.from_settings(settings)
    assert limits.regime(0.4) == "CALM"
    assert limits.regime(2.0) == "NORMAL"
    assert limits.regime(4.0) == "STORM"
    assert limits.adaptive_risk_amount(1000, "CALM") == 15.0
    assert limits.adaptive_risk_amount(1000, "STORM") == 5.0
    assert limits.as_dict()["risk_mode"] == "adaptive"


def test_atr_sizing_shrinks_in_high_volatility():
    base = dict(
        equity=1000, cash=1000, risk_amount=10, price=100,
        stop_mult=1.5, target_mult=2.5, max_position=1000, min_order_size=0,
    )
    calm = atr_position_size(**base, atr=1.0)
    storm = atr_position_size(**base, atr=5.0)
    assert calm.amount > storm.amount
    assert calm.stop_price > storm.stop_price
    assert calm.take_profit < storm.take_profit
    assert storm.risk_amount > 0


def test_atr_sizing_requires_minimums():
    result = atr_position_size(
        equity=1000, cash=1000, risk_amount=10, price=0.01,
        atr=0.0001, stop_mult=1.5, target_mult=2.5,
        max_position=100, min_order_size=20000,
    )
    assert result.amount == 0
    assert "minimum" in result.reason


def test_pair_zscore_detects_dislocation(isolated_database):
    settings = get_settings()
    analyzer = PairAnalyzer(settings)
    a = make_candles(80, drift=0.5)
    b = make_candles(80, drift=0.0)
    z = analyzer.zscore(a, b)
    signal = analyzer.evaluate("BTC/USDT", "ETH/USD", z)
    assert signal.action in ("BUY_B", "BUY_A", "CLOSE", "WAIT")
    assert analyzer.evaluate("A", "B", -3.0).action == "BUY_A"
    assert analyzer.evaluate("A", "B", 0.1).action == "CLOSE"
    assert len(analyzer.pairs()) == 2


async def test_reset_paper_state_clears_history_and_sets_capital(isolated_database):
    from profitra.db.base import session_scope
    from profitra.db.models import Position, Trade
    from profitra.db.repositories import SettingsRepository
    from profitra.portfolio.maintenance import reset_paper_state

    async with session_scope() as session:
        session.add(Position(
            id="p1", instrument="BTC/USDT", mode="PAPER", side="BUY",
            amount=1, entry_price=100, entry_fee=0, opened_at=utcnow(),
        ))
        session.add(Trade(
            id="t1", mode="PAPER", instrument="BTC/USDT", side="BUY",
            amount=1, entry_price=100, pnl=0, pnl_pct=0, opened_at=utcnow(),
        ))
    result = await reset_paper_state(5.0)
    assert result["new_capital"] == 5.0
    async with session_scope() as session:
        assert await session.get(Position, "p1") is None
        assert await session.get(Trade, "t1") is None
        assert await SettingsRepository(session).get("portfolio_cash_v1") == 5.0


def test_settings_validate_assignment(isolated_database):
    import pytest
    from pydantic import ValidationError

    settings = Settings()
    with pytest.raises(ValidationError):
        settings.risk_per_trade_pct = 50
