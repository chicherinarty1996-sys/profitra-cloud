"""Shared test fixtures — isolated SQLite databases, no network and no real funds."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from profitra.config import get_settings
from profitra.core.events import EventBus
from profitra.db.base import create_tables, init_engine
from profitra.market.providers import Candle, MarketDataAggregator, Ticker


@pytest.fixture(autouse=True)
async def isolated_database(tmp_path, monkeypatch):
    db_path = tmp_path / "profitra_test.db"
    monkeypatch.setenv("PROFITRA_DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    monkeypatch.setenv("PROFITRA_INITIAL_CAPITAL", "1000.0")
    monkeypatch.setenv("PROFITRA_API_TOKEN", "test-api-token")
    monkeypatch.setenv("PROFITRA_TELEGRAM_ALLOWED_USER_IDS", "12345")
    monkeypatch.setenv("PROFITRA_TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("PROFITRA_NEWS_ENABLED", "false")
    monkeypatch.setenv("PROFITRA_BACKUP_ENABLED", "false")
    get_settings.cache_clear()
    settings = get_settings()
    engine = init_engine(settings.database_url)
    await create_tables()
    yield settings
    await engine.dispose()
    get_settings.cache_clear()


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


def make_candles(count: int = 120, *, start_price: float = 100.0, drift: float = 0.5) -> list[Candle]:
    base = datetime(2026, 1, 1, tzinfo=UTC)
    candles = []
    price = start_price
    switch = int(count * 0.45)
    for i in range(count):
        direction = drift if i < switch else -drift * 1.2
        price = max(1.0, price + direction + (1 if i % 7 == 0 else -0.3))
        candles.append(Candle(
            open_time=base + timedelta(hours=i), open=price - 0.2,
            high=price + 0.8, low=price - 0.8, close=price,
            volume=1000 + (i % 5) * 100,
        ))
    return candles


def make_ticker(symbol: str = "BTC/USDT", price: float = 100.0, *, age_seconds: float = 0) -> Ticker:
    from profitra.core.utils import utcnow

    return Ticker(
        symbol=symbol, last=price, bid=price * 0.999, ask=price * 1.001,
        volume_24h=1_000_000.0, change_pct=1.0,
        ts=utcnow() - timedelta(seconds=age_seconds), source="test",
    )


class FakeProvider:
    name = "fake"

    def __init__(self, candles: list[Candle] | None = None, ticker: Ticker | None = None) -> None:
        self.candles = candles or make_candles()
        self.ticker = ticker or make_ticker()

    async def get_ticker(self, symbol: str) -> Ticker:
        return self.ticker

    async def get_candles(self, symbol: str, interval_minutes: int = 60, limit: int = 200) -> list[Candle]:
        return self.candles[-limit:]

    async def list_instruments(self) -> list[dict[str, Any]]:
        return [
            {"symbol": "BTC/USDT", "status": "online", "exchange": "fake"},
            {"symbol": "ETH/USDT", "status": "online", "exchange": "fake"},
            {"symbol": "SOL/USDT", "status": "online", "exchange": "fake"},
        ]

    async def get_tickers(self, symbols: list[str]) -> list[Ticker]:
        return [make_ticker(s) for s in symbols]

    async def close(self) -> None:
        return None


def fake_aggregator(candles: list[Candle] | None = None, ticker: Ticker | None = None) -> MarketDataAggregator:
    return MarketDataAggregator(primary=FakeProvider(candles, ticker),  # type: ignore[arg-type]
                                fallback=FakeProvider(candles, ticker))  # type: ignore[arg-type]


def intent(**overrides: Any):
    from profitra.execution.models import OrderIntent

    defaults = {
        "symbol": "BTC/USDT", "side": "BUY", "amount": 0.1,
        "reference_price": 100.0, "stop_price": 98.0, "mode": "PAPER",
    }
    defaults.update(overrides)
    return OrderIntent(**defaults)
