"""Indicator math must be deterministic and numerically correct."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from profitra.market.analyst import MarketAnalyst
from profitra.market.indicators import adx, atr, bollinger, ema, macd, rsi, sma, vwap
from tests.conftest import make_candles, make_ticker


def test_sma_ema_basic():
    values = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    assert sma(values, 3).dropna().tolist() == [2.0, 3.0, 4.0]
    assert np.isclose(ema(values, 3).iloc[-1], 4.0625, atol=1e-5)


def test_rsi_bounds_and_direction():
    rising = pd.Series([float(i) for i in range(1, 40)])
    falling = pd.Series([float(40 - i) for i in range(1, 40)])
    assert rsi(rising).iloc[-1] == pytest.approx(100.0)
    assert rsi(falling).iloc[-1] == pytest.approx(0.0)
    flat = pd.Series([10.0] * 40)
    assert 0 <= rsi(flat).iloc[-1] <= 100


def test_macd_and_bollinger_shapes():
    values = pd.Series(np.linspace(90, 120, 60))
    macd_df = macd(values)
    assert list(macd_df.columns) == ["macd", "signal", "histogram"]
    bb = bollinger(values, 20).dropna()
    assert (bb["upper"] >= bb["middle"]).all()
    assert (bb["middle"] >= bb["lower"]).all()


def test_atr_adx_vwap():
    candles = make_candles(80)
    df = pd.DataFrame([c.as_dict() for c in candles])
    high, low, close = df["high"], df["low"], df["close"]
    assert atr(high, low, close).dropna().gt(0).all()
    adx_df = adx(high, low, close)
    assert adx_df["adx"].dropna().ge(0).all()
    assert vwap(high, low, close, df["volume"]).notna().all()


def test_market_analyst_is_deterministic():
    candles = make_candles(120)
    analyst = MarketAnalyst()
    a = analyst.analyze("BTC/USDT", candles, make_ticker())
    b = analyst.analyze("BTC/USDT", candles, make_ticker())
    assert a.as_dict() == b.as_dict()
    assert -1 <= a.score <= 1
    assert 0 <= a.confidence <= 1
    assert a.reasons
