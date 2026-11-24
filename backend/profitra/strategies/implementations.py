"""Five independent strategy families. Each uses multiple confirming factors."""

from __future__ import annotations

import numpy as np
import pandas as pd

from profitra.market.indicators import adx, atr, bollinger, ema, macd, rsi
from profitra.market.providers import Candle
from profitra.strategies.base import Signal, Strategy, signal_series


def _frame(candles: list[Candle]) -> pd.DataFrame:
    return pd.DataFrame([c.as_dict() for c in candles])


def _f(series: pd.Series, i: int, default: float = 0.0) -> float:
    value = series.iloc[i]
    return float(value) if np.isfinite(value) else default


class TrendFollowingStrategy(Strategy):
    id = "trend_following"
    name = "Trend Following"
    family = "TREND"
    version = "1.0.0"
    description = "EMA crossover confirmed by ADX trend strength and price structure."

    @classmethod
    def default_params(cls) -> dict[str, object]:
        return {"fast": 20, "slow": 50, "adx_min": 22.0, "adx_exit": 15.0}

    def generate_signals(self, candles: list[Candle]) -> list[Signal]:
        if len(candles) < 60:
            return [Signal(i, c.open_time, "HOLD", 0.0, "insufficient history") for i, c in enumerate(candles)]
        df = _frame(candles)
        close = df["close"].astype(float)
        fast = ema(close, int(self.params["fast"]))
        slow = ema(close, int(self.params["slow"]))
        trend = adx(df["high"], df["low"], close)
        decisions: dict[int, tuple[str, float, str]] = {}
        for i in range(1, len(candles)):
            if np.isnan(slow.iloc[i]) or np.isnan(trend["adx"].iloc[i]):
                continue
            cross_up = fast.iloc[i] > slow.iloc[i] and fast.iloc[i - 1] <= slow.iloc[i - 1]
            cross_down = fast.iloc[i] < slow.iloc[i] and fast.iloc[i - 1] >= slow.iloc[i - 1]
            strength_adx = min(_f(trend["adx"], i) / 40.0, 1.0)
            if cross_up and _f(trend["adx"], i) >= float(self.params["adx_min"]):
                decisions[i] = ("BUY", 0.5 + 0.5 * strength_adx, "EMA cross up with ADX confirmation")
            elif cross_down:
                decisions[i] = ("SELL", 0.7, "EMA cross down")
            elif _f(trend["adx"], i) < float(self.params["adx_exit"]):
                decisions[i] = ("SELL", 0.4, "trend strength collapsed")
        return signal_series(candles, decisions)


class MeanReversionStrategy(Strategy):
    id = "mean_reversion"
    name = "Mean Reversion"
    family = "MEAN_REVERSION"
    version = "1.0.0"
    description = "RSI extremes plus Bollinger position, gated by low trend strength."

    @classmethod
    def default_params(cls) -> dict[str, object]:
        return {"period": 14, "rsi_low": 30.0, "rsi_high": 70.0, "adx_max": 25.0}

    def generate_signals(self, candles: list[Candle]) -> list[Signal]:
        if len(candles) < 30:
            return [Signal(i, c.open_time, "HOLD", 0.0, "insufficient history") for i, c in enumerate(candles)]
        df = _frame(candles)
        close = df["close"].astype(float)
        rsi_series = rsi(close, int(self.params["period"]))
        bb = bollinger(close)
        trend = adx(df["high"], df["low"], close)
        decisions: dict[int, tuple[str, float, str]] = {}
        for i in range(len(candles)):
            adx_value = _f(trend["adx"], i, 100.0)
            if adx_value > float(self.params["adx_max"]):
                continue
            pb = _f(bb["percent_b"], i, 0.5)
            r = _f(rsi_series, i, 50.0)
            if r < float(self.params["rsi_low"]) and pb < 0.2:
                decisions[i] = ("BUY", min(1.0, (30 - r) / 20 + (0.2 - pb)), "oversold RSI and low Bollinger position")
            elif r > float(self.params["rsi_high"]) and pb > 0.8:
                decisions[i] = (
                    "SELL", min(1.0, (r - 70) / 20 + (pb - 0.8)),
                    "overbought RSI and high Bollinger position",
                )
        return signal_series(candles, decisions)


class MomentumStrategy(Strategy):
    id = "momentum"
    name = "Momentum"
    family = "MOMENTUM"
    version = "1.0.0"
    description = "Price momentum confirmed by MACD histogram and relative volume."

    @classmethod
    def default_params(cls) -> dict[str, object]:
        return {"rsi_min": 55.0, "rsi_exit": 45.0, "volume_mult": 1.2}

    def generate_signals(self, candles: list[Candle]) -> list[Signal]:
        if len(candles) < 35:
            return [Signal(i, c.open_time, "HOLD", 0.0, "insufficient history") for i, c in enumerate(candles)]
        df = _frame(candles)
        close = df["close"].astype(float)
        rsi_series = rsi(close)
        macd_df = macd(close)
        vol_ma = df["volume"].rolling(20, min_periods=20).mean()
        decisions: dict[int, tuple[str, float, str]] = {}
        for i in range(len(candles)):
            r = _f(rsi_series, i, 50.0)
            hist = _f(macd_df["histogram"], i)
            volume_ratio = _f(df["volume"], i) / max(_f(vol_ma, i, 1.0), 1e-9)
            if r > float(self.params["rsi_min"]) and hist > 0 and volume_ratio > float(self.params["volume_mult"]):
                decisions[i] = ("BUY", min(1.0, (r - 50) / 30 + min(volume_ratio / 3, 0.3)),
                                "momentum with MACD and volume confirmation")
            elif r < float(self.params["rsi_exit"]) or hist < 0:
                decisions[i] = ("SELL", 0.6, "momentum faded")
        return signal_series(candles, decisions)


class BreakoutStrategy(Strategy):
    id = "breakout"
    name = "Breakout"
    family = "BREAKOUT"
    version = "1.0.0"
    description = "Close beyond the prior N-candle range with volume expansion."

    @classmethod
    def default_params(cls) -> dict[str, object]:
        return {"lookback": 20, "volume_mult": 1.3}

    def generate_signals(self, candles: list[Candle]) -> list[Signal]:
        lookback = int(self.params["lookback"])
        if len(candles) < lookback + 15:
            return [Signal(i, c.open_time, "HOLD", 0.0, "insufficient history") for i, c in enumerate(candles)]
        df = _frame(candles)
        close = df["close"].astype(float)
        prior_high = df["high"].rolling(lookback).max().shift(1)
        prior_low = df["low"].rolling(lookback).min().shift(1)
        vol_ma = df["volume"].rolling(20, min_periods=20).mean()
        decisions: dict[int, tuple[str, float, str]] = {}
        for i in range(lookback, len(candles)):
            if np.isnan(prior_high.iloc[i]) or np.isnan(vol_ma.iloc[i]):
                continue
            volume_ratio = _f(df["volume"], i) / max(_f(vol_ma, i, 1.0), 1e-9)
            if close.iloc[i] > prior_high.iloc[i] and volume_ratio > float(self.params["volume_mult"]):
                decisions[i] = ("BUY", min(1.0, 0.5 + volume_ratio / 6), "upside range breakout with volume")
            elif close.iloc[i] < prior_low.iloc[i]:
                decisions[i] = ("SELL", 0.7, "downside range breakout")
        return signal_series(candles, decisions)


class VolatilityStrategy(Strategy):
    id = "volatility_breakout"
    name = "Volatility Regime"
    family = "VOLATILITY"
    version = "1.0.0"
    description = "ATR expansion combined with Bollinger band departure."

    @classmethod
    def default_params(cls) -> dict[str, object]:
        return {"atr_period": 14, "expansion": 1.25}

    def generate_signals(self, candles: list[Candle]) -> list[Signal]:
        if len(candles) < 45:
            return [Signal(i, c.open_time, "HOLD", 0.0, "insufficient history") for i, c in enumerate(candles)]
        df = _frame(candles)
        close = df["close"].astype(float)
        atr_series = atr(df["high"], df["low"], close, int(self.params["atr_period"]))
        atr_ma = atr_series.rolling(20, min_periods=20).mean()
        bb = bollinger(close)
        decisions: dict[int, tuple[str, float, str]] = {}
        for i in range(len(candles)):
            if np.isnan(atr_ma.iloc[i]):
                continue
            expansion = _f(atr_series, i) / max(_f(atr_ma, i, 1e-9), 1e-9)
            if expansion < float(self.params["expansion"]):
                continue
            pb = _f(bb["percent_b"], i, 0.5)
            if pb > 0.95:
                decisions[i] = ("BUY", min(1.0, 0.4 + (expansion - 1) / 2), "volatility expansion above upper band")
            elif pb < 0.05:
                decisions[i] = ("SELL", 0.7, "volatility expansion below lower band")
        return signal_series(candles, decisions)


STRATEGY_CLASSES: tuple[type[Strategy], ...] = (
    TrendFollowingStrategy, MeanReversionStrategy, MomentumStrategy,
    BreakoutStrategy, VolatilityStrategy,
)
