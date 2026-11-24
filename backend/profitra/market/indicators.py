"""Technical indicators — pure deterministic math, no trading rules."""

from __future__ import annotations

import pandas as pd


def sma(values: pd.Series, period: int) -> pd.Series:
    return values.rolling(window=period, min_periods=period).mean()


def ema(values: pd.Series, period: int) -> pd.Series:
    return values.ewm(span=period, adjust=False, min_periods=period).mean()


def rsi(values: pd.Series, period: int = 14) -> pd.Series:
    delta = values.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, float("nan"))
    result = 100 - (100 / (1 + rs))
    return result.fillna(50.0).where(avg_loss != 0, 100.0)


def macd(values: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(values, fast) - ema(values, slow)
    signal_line = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({
        "macd": line, "signal": signal_line, "histogram": line - signal_line,
    })


def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    return pd.concat([
        high - low, (high - prev_close).abs(), (low - prev_close).abs(),
    ], axis=1).max(axis=1)


def atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    return true_range(high, low, close).ewm(
        alpha=1 / period, adjust=False, min_periods=period
    ).mean()


def bollinger(values: pd.Series, period: int = 20, std: float = 2.0) -> pd.DataFrame:
    middle = sma(values, period)
    rolling_std = values.rolling(period, min_periods=period).std()
    upper = middle + rolling_std * std
    lower = middle - rolling_std * std
    width = (upper - lower).replace(0.0, float("nan"))
    return pd.DataFrame({
        "upper": upper, "middle": middle, "lower": lower,
        "bandwidth_pct": (upper - lower) / middle * 100,
        "percent_b": (values - lower) / width,
    })


def vwap(high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series) -> pd.Series:
    typical = (high + low + close) / 3
    cumulative_pv = (typical * volume).cumsum()
    cumulative_v = volume.cumsum().replace(0.0, float("nan"))
    return cumulative_pv / cumulative_v


def adx(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.DataFrame:
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = pd.Series(
        [(u if u > d and u > 0 else 0.0) for u, d in zip(up_move, down_move, strict=False)],
        index=high.index, dtype=float,
    )
    minus_dm = pd.Series(
        [(d if d > u and d > 0 else 0.0) for u, d in zip(up_move, down_move, strict=False)],
        index=high.index, dtype=float,
    )
    atr_series = true_range(high, low, close).ewm(alpha=1 / period, adjust=False).mean()
    plus_di = 100 * plus_dm.ewm(alpha=1 / period, adjust=False).mean() / atr_series.replace(0.0, float("nan"))
    minus_di = 100 * minus_dm.ewm(alpha=1 / period, adjust=False).mean() / atr_series.replace(0.0, float("nan"))
    dx = (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, float("nan")) * 100
    return pd.DataFrame({
        "adx": dx.ewm(alpha=1 / period, adjust=False).mean(),
        "plus_di": plus_di, "minus_di": minus_di,
    })
