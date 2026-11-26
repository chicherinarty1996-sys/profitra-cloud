"""Market Analyst: quantitative, explainable analysis. Produces factors, not orders."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from profitra.core.utils import safe_float
from profitra.market.indicators import adx, atr, bollinger, ema, macd, rsi, vwap
from profitra.market.providers import Candle, Ticker


@dataclass(slots=True)
class Analysis:
    symbol: str
    score: float
    confidence: float
    factors: dict[str, float] = field(default_factory=dict)
    indicators: dict[str, float] = field(default_factory=dict)
    levels: dict[str, float] = field(default_factory=dict)
    regime: str = "UNKNOWN"
    reasons: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol, "score": round(self.score, 4),
            "confidence": round(self.confidence, 4), "factors": self.factors,
            "indicators": self.indicators, "levels": self.levels,
            "regime": self.regime, "reasons": self.reasons,
        }


class MarketAnalyst:
    """All maths is deterministic; the same candles always give the same analysis."""

    FEATURE_WEIGHTS = {
        "trend": 0.30, "momentum": 0.20, "mean_reversion": 0.15,
        "volume": 0.10, "microstructure": 0.10, "volatility": 0.15,
    }

    def analyze(self, symbol: str, candles: list[Candle], ticker: Ticker | None = None) -> Analysis:
        if not candles:
            return Analysis(symbol=symbol, score=0.0, confidence=0.0, reasons=["no candle data"])

        df = pd.DataFrame([c.as_dict() for c in candles]).sort_values("open_time")
        close = df["close"].astype(float)
        high = df["high"].astype(float)
        low = df["low"].astype(float)
        volume = df["volume"].astype(float)
        last = float(close.iloc[-1]) or 1.0

        n = len(df)
        fast = ema(close, min(20, max(2, n // 2)))
        slow = ema(close, min(50, max(3, n - 1)))
        macd_df = macd(close)
        rsi_series = rsi(close)
        atr_series = atr(high, low, close)
        bb = bollinger(close)
        adx_df = adx(high, low, close)
        vwap_series = vwap(high, low, close, volume)

        def latest(series: pd.Series) -> float:
            value = series.dropna()
            return safe_float(value.iloc[-1]) if not value.empty else 0.0

        indicators = {
            "close": round(last, 8),
            "ema_fast": round(latest(fast), 8),
            "ema_slow": round(latest(slow), 8),
            "rsi": round(latest(rsi_series), 2),
            "macd": round(latest(macd_df["macd"]), 8),
            "macd_hist": round(latest(macd_df["histogram"]), 8),
            "atr": round(latest(atr_series), 8),
            "atr_pct": round(latest(atr_series) / last * 100, 3),
            "bb_percent_b": round(latest(bb["percent_b"]), 3),
            "bb_bandwidth_pct": round(latest(bb["bandwidth_pct"]), 3),
            "adx": round(latest(adx_df["adx"]), 2),
            "vwap": round(latest(vwap_series), 8),
        }

        trend_strength = min(indicators["adx"] / 40.0, 1.0)
        trend_dir = 1.0 if indicators["ema_fast"] > indicators["ema_slow"] else -1.0
        price_above_vwap = 1.0 if indicators["vwap"] and last > indicators["vwap"] else -1.0
        trend = trend_dir * (0.5 + 0.5 * trend_strength) * 0.8 + price_above_vwap * 0.2

        momentum = (
            (indicators["rsi"] - 50.0) / 50.0 * 0.6
            + np.tanh(indicators["macd_hist"] / (indicators["atr"] or last * 0.01)) * 0.4
        )

        mean_rev = -(indicators["bb_percent_b"] - 0.5) * 2 if 0 < trend_strength < 0.6 else 0.0

        vol_mean = safe_float(volume.tail(20).mean()) or 1.0
        vol_anomaly = safe_float(volume.iloc[-1]) / vol_mean - 1.0
        volume_factor = float(np.tanh(vol_anomaly)) * trend_dir

        atr_pct = indicators["atr_pct"]
        if atr_pct < 0.5:
            volatility_factor, regime = 0.2, "LOW_VOLATILITY"
        elif atr_pct < 2.0:
            volatility_factor, regime = 0.0, "NORMAL"
        elif atr_pct < 5.0:
            volatility_factor, regime = -0.2, "HIGH_VOLATILITY"
        else:
            volatility_factor, regime = -0.5, "EXTREME_VOLATILITY"
        atr_regime = "STORM" if atr_pct >= 3.0 else "CALM" if atr_pct <= 0.8 else "NORMAL"
        indicators["atr_regime"] = atr_regime

        microstructure = 0.0
        reasons: list[str] = []
        if ticker is not None:
            spread = ticker.spread_pct
            if spread > 1.0:
                microstructure = -0.5
                reasons.append(f"spread {spread:.2f}% is too wide")
            elif spread > 0.2:
                microstructure = -0.2
                reasons.append(f"spread {spread:.2f}% is elevated")
            else:
                microstructure = 0.2
                reasons.append(f"spread {spread:.3f}% is acceptable")

        factors = {
            "trend": float(np.clip(trend, -1, 1)),
            "momentum": float(np.clip(momentum, -1, 1)),
            "mean_reversion": float(np.clip(mean_rev, -1, 1)),
            "volume": float(np.clip(volume_factor, -1, 1)),
            "microstructure": microstructure,
            "volatility": volatility_factor,
        }
        score = sum(factors[k] * w for k, w in self.FEATURE_WEIGHTS.items() if k in factors)
        score = float(np.clip(score, -1, 1))

        data_quality = min(n / 50.0, 1.0)
        agreement = 1.0 - float(np.std(list(factors.values()))) / 2.0
        confidence = float(np.clip(data_quality * max(agreement, 0.1), 0.0, 1.0))
        confidence *= {"CALM": 1.0, "NORMAL": 0.95, "STORM": 0.75}[atr_regime]

        levels = {
            "support": round(float(low.tail(min(20, n)).min()), 8),
            "resistance": round(float(high.tail(min(20, n)).max()), 8),
            "recent_high": round(float(high.max()), 8),
            "recent_low": round(float(low.min()), 8),
        }
        if trend > 0.3:
            reasons.append("short-term EMA above slow EMA with trend confirmation")
        elif trend < -0.3:
            reasons.append("short-term EMA below slow EMA")
        if abs(indicators["rsi"] - 50) > 25:
            reasons.append(f"RSI at {indicators['rsi']} is extended")
        if abs(vol_anomaly) > 0.5:
            reasons.append(f"volume deviation {vol_anomaly:+.0%} from 20-period average")
        reasons.append(f"volatility regime: {regime}")

        return Analysis(
            symbol=symbol, score=score, confidence=confidence, factors=factors,
            indicators=indicators, levels=levels, regime=regime, reasons=reasons,
        )
