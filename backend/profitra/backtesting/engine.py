"""Event-driven backtester with no look-ahead bias and realistic transaction costs."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from profitra.backtesting.metrics import compute_metrics
from profitra.config import DEFAULT_FEE_PCT, DEFAULT_SLIPPAGE_PCT, DEFAULT_SPREAD_PCT
from profitra.market.providers import Candle
from profitra.strategies.base import Strategy


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    initial_capital: float = 1000.0
    # Same assumptions as PAPER execution; no cheaper fills in backtests.
    fee_pct: float = DEFAULT_FEE_PCT
    slippage_pct: float = DEFAULT_SLIPPAGE_PCT
    spread_pct: float = DEFAULT_SPREAD_PCT
    position_pct: float = 0.5  # fraction of equity committed per trade
    allow_short: bool = False  # spot only; no leverage or margin


@dataclass(slots=True)
class BacktestResult:
    strategy_id: str
    version: str
    dataset: str
    metrics: dict[str, float] = field(default_factory=dict)
    equity_curve: list[float] = field(default_factory=list)
    trades: list[dict[str, Any]] = field(default_factory=list)
    bars: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id, "version": self.version,
            "dataset": self.dataset, "metrics": self.metrics,
            "equity_curve": [round(v, 4) for v in self.equity_curve],
            "trades": self.trades, "bars": self.bars,
        }


class Backtester:
    """Signals are computed on bar i and executed at bar i+1's open."""

    def __init__(self, config: BacktestConfig | None = None) -> None:
        self.config = config or BacktestConfig()

    def run(
        self, strategy: Strategy, candles: list[Candle], *, dataset: str = "train"
    ) -> BacktestResult:
        result = BacktestResult(strategy_id=strategy.id, version=strategy.version, dataset=dataset)
        if len(candles) < 2:
            return result
        signals = strategy.generate_signals(candles)
        cfg = self.config
        cash = cfg.initial_capital
        qty = 0.0
        entry_price = 0.0
        entry_index = 0
        entry_fee = 0.0
        entry_reason = ""
        equity: list[float] = []
        trades: list[dict[str, Any]] = []
        in_position_bars = 0
        buy_cost = 1 + (cfg.slippage_pct + cfg.spread_pct / 2) / 100
        sell_cost = 1 - (cfg.slippage_pct + cfg.spread_pct / 2) / 100
        fee_rate = cfg.fee_pct / 100

        for i in range(len(candles)):
            candle = candles[i]
            # Execute the decision derived from the *previous* closed bar at
            # this bar's open. signal[i] uses candle[i]'s close, so reading it
            # here would be look-ahead.
            signal = signals[i - 1] if 0 <= i - 1 < len(signals) else None
            if i > 0:
                action = signal.action if signal is not None else "HOLD"
                if qty > 0 and action == "SELL":
                    exit_price = candle.open * sell_cost
                    exit_fee = qty * exit_price * fee_rate
                    cash += qty * exit_price - exit_fee
                    pnl = qty * (exit_price - entry_price) - entry_fee - exit_fee
                    notional = qty * entry_price
                    trades.append({
                        "symbol": "backtest", "side": "BUY", "qty": qty,
                        "entry_price": round(entry_price, 8), "exit_price": round(exit_price, 8),
                        "pnl": round(pnl, 4), "pnl_pct": round(pnl / notional * 100, 4) if notional else 0.0,
                        "fees": round(entry_fee + exit_fee, 4),
                        "entry_reason": entry_reason,
                        "exit_reason": signal.reason if signal is not None else "",
                        "bars_held": i - entry_index,
                    })
                    qty, entry_price = 0.0, 0.0
                elif qty == 0 and action == "BUY":
                    price = candle.open * buy_cost
                    notional = (cash * cfg.position_pct)
                    fee = notional * fee_rate
                    qty = (notional - fee) / price if price > 0 else 0.0
                    if qty > 0:
                        cash -= notional
                        entry_price, entry_fee = price, fee
                        entry_index = i
                        entry_reason = signal.reason if signal is not None else ""
            mark = cash + qty * candle.close
            equity.append(mark)
            if qty > 0:
                in_position_bars += 1

        benchmark = (
            cfg.initial_capital * (candles[-1].close / candles[0].close) * (1 - fee_rate)
            if candles[0].close > 0 else cfg.initial_capital
        )
        benchmark_return = (benchmark / cfg.initial_capital - 1) * 100
        result.equity_curve = equity
        result.trades = trades
        result.bars = len(candles)
        result.metrics = compute_metrics(
            equity, trades,
            benchmark_return_pct=benchmark_return,
            exposure=in_position_bars / len(candles),
        )
        return result

    def validate(self, strategy: Strategy, candles: list[Candle], *, folds: int = 4) -> dict[str, Any]:
        """Sequential train / validation / walk-forward check with OOS segments."""
        if len(candles) < folds * 30:
            folds = max(2, len(candles) // 30)
        if folds < 2:
            return {"error": "insufficient data", "train": None, "validation": None}
        split = int(len(candles) * 0.6)
        train = self.run(strategy, candles[:split], dataset="train")
        validation = self.run(strategy, candles[split:], dataset="validation")
        fold_size = len(candles) // folds
        oos_results = [
            self.run(strategy, candles[i * fold_size : (i + 1) * fold_size], dataset="walk_forward")
            for i in range(1, folds)
        ]
        train_return = train.metrics.get("total_return_pct", 0.0)
        val_return = validation.metrics.get("total_return_pct", 0.0)
        degradation = train_return - val_return
        return {
            "train": train.as_dict(), "validation": validation.as_dict(),
            "walk_forward": [r.as_dict() for r in oos_results],
            "robustness": {
                "train_vs_validation_degradation_pct": round(degradation, 4),
                "overfitting_risk": "HIGH" if degradation > 10 else "MODERATE" if degradation > 4 else "LOW",
                "validation_positive_after_costs": val_return > 0,
                "all_folds_profitable": all(
                    r.metrics.get("total_return_pct", 0) > 0 for r in oos_results
                ),
            },
        }
