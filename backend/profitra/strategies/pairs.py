"""Relative-value pair signal (long-only implementation).

We compute the Z-Score of the log-price ratio of two correlated assets.
When the spread is stretched above the entry threshold, the laggard is bought.
True market-neutral shorting is not used: spot accounts have no short leg.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from profitra.config import Settings, get_settings
from profitra.core.logging import get_logger
from profitra.market.providers import Candle

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class PairSignal:
    symbol_a: str
    symbol_b: str
    zscore: float
    action: str  # BUY_A | BUY_B | CLOSE | WAIT
    buy_symbol: str = ""
    reason: str = ""


class PairAnalyzer:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def zscore(self, a: list[Candle], b: list[Candle], window: int | None = None) -> float:
        window = window or self.settings.pairs_window
        prices_a = pd.Series([c.close for c in a], dtype=float)
        prices_b = pd.Series([c.close for c in b], dtype=float)
        n = min(len(prices_a), len(prices_b), window)
        if n < 10:
            return 0.0
        log_ratio = np.log(prices_a.tail(n).to_numpy() / prices_b.tail(n).to_numpy())
        mean = float(np.mean(log_ratio))
        std = float(np.std(log_ratio))
        if std <= 0:
            return 0.0
        return float((log_ratio[-1] - mean) / std)

    def evaluate(self, symbol_a: str, symbol_b: str, z: float) -> PairSignal:
        if abs(z) <= self.settings.pairs_exit_z:
            return PairSignal(symbol_a, symbol_b, z, "CLOSE", reason="spread converged")
        if z >= self.settings.pairs_entry_z:
            return PairSignal(
                symbol_a, symbol_b, z, "BUY_B", symbol_b,
                f"{symbol_a} outperformed {symbol_b} (z={z:.2f})",
            )
        if z <= -self.settings.pairs_entry_z:
            return PairSignal(
                symbol_a, symbol_b, z, "BUY_A", symbol_a,
                f"{symbol_b} outperformed {symbol_a} (z={z:.2f})",
            )
        return PairSignal(symbol_a, symbol_b, z, "WAIT", reason="spread within normal range")

    def pairs(self) -> list[tuple[str, str]]:
        result: list[tuple[str, str]] = []
        for item in self.settings.pairs_list.split(","):
            if ":" in item:
                left, right = item.split(":", 1)
                result.append((left.strip(), right.strip()))
        return result

    async def scan(self, get_candles) -> list[PairSignal]:
        signals: list[PairSignal] = []
        for symbol_a, symbol_b in self.pairs():
            try:
                candles_a = await get_candles(symbol_a, 60, 200)
                candles_b = await get_candles(symbol_b, 60, 200)
                z = self.zscore(candles_a, candles_b)
                signal = self.evaluate(symbol_a, symbol_b, z)
                if signal.action != "WAIT":
                    signals.append(signal)
            except Exception as exc:  # noqa: BLE001 - one bad pair must not stop the cycle
                logger.warning("pair scan failed", extra={
                    "pair": f"{symbol_a}:{symbol_b}", "error": str(exc)[:120],
                })
        return signals
