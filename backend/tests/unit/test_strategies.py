"""Strategy signals, backtest costs and overfitting protection."""

from __future__ import annotations

import math

import pytest

from profitra.backtesting.engine import BacktestConfig, Backtester
from profitra.backtesting.metrics import compute_metrics, max_drawdown_pct
from profitra.config import DEFAULT_FEE_PCT, DEFAULT_SLIPPAGE_PCT, DEFAULT_SPREAD_PCT
from profitra.strategies.base import Strategy, signal_series
from profitra.strategies.implementations import STRATEGY_CLASSES
from tests.conftest import make_candles


class _FixedSignalStrategy(Strategy):
    """Deterministic BUY on bar 1, SELL on bar 3 — no indicator dependency."""

    id = "fixed_signal_test"

    def generate_signals(self, candles):
        return signal_series(candles, {
            1: ("BUY", 1.0, "deterministic-buy"),
            3: ("SELL", 1.0, "deterministic-sell"),
        })


def test_backtest_default_costs_match_shared_paper_assumptions():
    config = BacktestConfig()
    assert config.fee_pct == DEFAULT_FEE_PCT
    assert config.slippage_pct == DEFAULT_SLIPPAGE_PCT
    assert config.spread_pct == DEFAULT_SPREAD_PCT
    assert (config.fee_pct, config.slippage_pct, config.spread_pct) == (0.26, 0.05, 0.02)


def test_backtest_fills_next_bar_open_not_signal_bar_open():
    """A signal computed on bar i must never fill at bar i's price."""
    candles = make_candles(10, drift=0.5)
    result = Backtester(BacktestConfig(fee_pct=0, slippage_pct=0, spread_pct=0)).run(
        _FixedSignalStrategy(), candles
    )

    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade["entry_price"] == pytest.approx(candles[2].open)
    assert trade["exit_price"] == pytest.approx(candles[4].open)
    assert trade["entry_reason"] == "deterministic-buy"
    assert trade["exit_reason"] == "deterministic-sell"
    assert trade["bars_held"] == 2


def test_all_strategies_produce_causal_signals():
    from tests.conftest import make_candles as base_candles

    trending = make_candles(150, drift=1.0)
    # Mean reversion needs an oscillating series, not a persistent trend.
    oscillating = []
    for i, candle in enumerate(base_candles(150, drift=0.0)):
        price = 100 + 12 * math.sin(i / 6)
        oscillating.append(candle.__class__(
            open_time=candle.open_time, open=price - 0.5, high=price + 1,
            low=price - 1, close=price, volume=candle.volume,
        ))
    volatile = []
    for i, candle in enumerate(trending):
        rng = 0.15 if i < 80 else 4.0
        volatile.append(candle.__class__(
            open_time=candle.open_time, open=candle.close - rng * 0.2,
            high=candle.close + rng, low=candle.close - rng,
            close=candle.close, volume=candle.volume,
        ))

    for cls in STRATEGY_CLASSES:
        # ADX filter disabled here to verify the RSI/Bollinger entry logic itself.
        strategy = cls({"adx_max": 100.0}) if cls.id == "mean_reversion" else cls()
        candles = oscillating if cls.id == "mean_reversion" else (
            volatile if cls.id == "volatility_breakout" else trending
        )
        signals = strategy.generate_signals(candles)
        assert len(signals) == len(candles)
        assert all(s.action in {"BUY", "SELL", "HOLD"} for s in signals)
        assert all(0 <= s.strength <= 1 for s in signals)
        assert any(s.action != "HOLD" for s in signals), strategy.id


def test_backtest_executes_next_bar_and_charges_costs():
    candles = make_candles(150, drift=1.0)
    strategy = STRATEGY_CLASSES[0]()
    result = Backtester().run(strategy, candles)
    assert result.bars == 150
    assert len(result.equity_curve) == 150
    if result.trades:
        trade = result.trades[0]
        assert trade["entry_price"] > 0
        assert trade["fees"] > 0
        assert trade["bars_held"] >= 1
    assert result.metrics["exposure"] >= 0


def test_zero_costs_vs_costs_reduces_returns():
    candles = make_candles(180, drift=0.8)
    strategy = STRATEGY_CLASSES[3]()
    free = Backtester(BacktestConfig(fee_pct=0, slippage_pct=0, spread_pct=0)).run(strategy, candles)
    costly = Backtester(BacktestConfig(fee_pct=1.0, slippage_pct=0.5, spread_pct=0.5)).run(strategy, candles)
    assert free.metrics["total_return_pct"] >= costly.metrics["total_return_pct"]


def test_metrics_and_drawdown():
    equity = [100, 110, 99, 120, 100]
    assert max_drawdown_pct(equity) > 0
    metrics = compute_metrics(equity, [{"pnl": 5, "pnl_pct": 5, "fees": 0.2}])
    assert metrics["trade_count"] == 1
    assert metrics["total_fees"] == 0.2
    assert "sharpe" in metrics


def test_validate_reports_robustness():
    candles = make_candles(200, drift=0.5)
    result = Backtester().validate(STRATEGY_CLASSES[2](), candles, folds=4)
    assert "train" in result and "validation" in result
    if "error" not in result:
        assert result["robustness"]["overfitting_risk"] in {"LOW", "MODERATE", "HIGH"}
