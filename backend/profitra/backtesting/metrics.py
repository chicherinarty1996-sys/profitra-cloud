"""Deterministic performance metrics shared by backtests and live auditing."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np


def max_drawdown_pct(equity: Sequence[float]) -> float:
    if not equity:
        return 0.0
    peak = equity[0]
    worst = 0.0
    for value in equity:
        peak = max(peak, value)
        if peak > 0:
            worst = min(worst, (value - peak) / peak * 100)
    return abs(worst)


def compute_metrics(
    equity: Sequence[float],
    trades: Sequence[dict[str, Any]],
    *,
    periods_per_year: int = 365 * 24,
    benchmark_return_pct: float = 0.0,
    exposure: float = 0.0,
) -> dict[str, float]:
    if len(equity) < 2:
        return {"total_return_pct": 0.0, "max_drawdown_pct": 0.0, "trade_count": len(trades)}

    equity_array = np.asarray(equity, dtype=float)
    returns = np.diff(equity_array) / np.where(equity_array[:-1] == 0, 1, equity_array[:-1])
    std = float(np.std(returns))
    sharpe = float(np.mean(returns) / std * math.sqrt(periods_per_year)) if std > 0 else 0.0
    downside = returns[returns < 0]
    downside_std = float(np.sqrt(np.mean(downside**2))) if len(downside) else 0.0
    sortino = float(np.mean(returns) / downside_std * math.sqrt(periods_per_year)) if downside_std > 0 else 0.0

    pnls = [float(t.get("pnl", 0)) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else (999.0 if gross_profit > 0 else 0.0)
    pcts = [float(t.get("pnl_pct", 0)) for t in trades]
    total_return = (equity_array[-1] / equity_array[0] - 1) * 100 if equity_array[0] > 0 else 0.0

    return {
        "total_return_pct": round(float(total_return), 4),
        "benchmark_return_pct": round(benchmark_return_pct, 4),
        "excess_return_pct": round(float(total_return) - benchmark_return_pct, 4),
        "max_drawdown_pct": round(max_drawdown_pct(equity), 4),
        "sharpe": round(sharpe, 4),
        "sortino": round(sortino, 4),
        "profit_factor": round(profit_factor, 4),
        "win_rate": round(len(wins) / len(pnls), 4) if pnls else 0.0,
        "trade_count": len(pnls),
        "avg_trade_pct": round(float(np.mean(pcts)), 4) if pcts else 0.0,
        "expectancy": round(float(np.mean(pnls)), 4) if pnls else 0.0,
        "total_fees": round(sum(float(t.get("fees", 0)) for t in trades), 4),
        "exposure": round(exposure, 4),
    }
