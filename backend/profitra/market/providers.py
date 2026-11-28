"""Market data providers.

All endpoints used here are public and keyless. Bybit is the single source.
Provider selection is recorded so every stored price can be traced to its origin.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from profitra.config import Settings, get_settings
from profitra.core.errors import DataError, ProviderUnavailableError
from profitra.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Candle:
    open_time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "open_time": self.open_time, "open": self.open, "high": self.high,
            "low": self.low, "close": self.close, "volume": self.volume,
        }


@dataclass(frozen=True, slots=True)
class Ticker:
    symbol: str
    last: float
    bid: float
    ask: float
    volume_24h: float
    change_pct: float
    ts: datetime
    source: str

    @property
    def spread_pct(self) -> float:
        mid = (self.bid + self.ask) / 2
        return (self.ask - self.bid) / mid * 100 if mid > 0 else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol, "last": self.last, "bid": self.bid, "ask": self.ask,
            "volume_24h": self.volume_24h, "change_pct": self.change_pct,
            "ts": self.ts, "spread_pct": self.spread_pct, "source": self.source,
        }


class MarketDataProvider(Protocol):
    name: str

    async def get_ticker(self, symbol: str) -> Ticker: ...

    async def get_candles(self, symbol: str, interval_minutes: int = 60, limit: int = 200) -> list[Candle]: ...

    async def close(self) -> None: ...


class _TTLCache:
    def __init__(self) -> None:
        self._data: dict[tuple[Any, ...], tuple[float, Any]] = {}

    def get(self, key: tuple[Any, ...], ttl: float) -> Any | None:
        item = self._data.get(key)
        if item is None:
            return None
        created, value = item
        if time.monotonic() - created > ttl:
            self._data.pop(key, None)
            return None
        return value

    def put(self, key: tuple[Any, ...], value: Any) -> None:
        self._data[key] = (time.monotonic(), value)


class MarketDataAggregator:
    """Primary/fallback router with a single public interface."""

    def __init__(
        self,
        primary: MarketDataProvider | None = None,
        fallback: MarketDataProvider | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        if primary is None:
            if self.settings.exchange_public == "binance":
                from profitra.market.binance_provider import BinancePublicProvider

                primary = BinancePublicProvider(self.settings)
            else:
                from profitra.market.bybit_provider import BybitPublicProvider

                primary = BybitPublicProvider(self.settings)
        self.primary = primary
        self.fallback = fallback or primary
        self.active_source = self.primary.name

    async def get_ticker(self, symbol: str) -> Ticker:
        for provider in self._ordered():
            try:
                ticker = await provider.get_ticker(symbol)
                self.active_source = provider.name
                return ticker
            except Exception as exc:  # noqa: BLE001 - fall back on any provider failure
                logger.warning("ticker provider failed", extra={
                    "provider": provider.name, "symbol": symbol, "error": str(exc)[:120],
                })
        raise ProviderUnavailableError(f"no provider could supply a ticker for {symbol}")

    async def get_tickers(self, symbols: list[str]) -> list[Ticker]:
        method = getattr(self.primary, "get_tickers", None)
        if method is None:
            result: list[Ticker] = []
            for symbol in symbols:
                try:
                    result.append(await self.get_ticker(symbol))
                except ProviderUnavailableError:
                    continue
            return result
        try:
            tickers = await method(symbols)
            self.active_source = self.primary.name
            return tickers
        except Exception as exc:  # noqa: BLE001
            logger.warning("batch ticker failed", extra={"error": str(exc)[:120]})
            result = []
            for symbol in symbols[:20]:
                try:
                    result.append(await self.get_ticker(symbol))
                except ProviderUnavailableError:
                    continue
            return result

    async def get_candles(self, symbol: str, interval_minutes: int = 60, limit: int = 200) -> list[Candle]:
        for provider in self._ordered():
            try:
                candles = await provider.get_candles(symbol, interval_minutes, limit)
                if candles:
                    self.active_source = provider.name
                    return candles
                raise DataError("provider returned no candles")
            except Exception as exc:  # noqa: BLE001
                logger.warning("candle provider failed", extra={
                    "provider": provider.name, "symbol": symbol, "error": str(exc)[:120],
                })
        raise ProviderUnavailableError(f"no provider could supply candles for {symbol}")

    async def list_instruments(self) -> list[dict[str, Any]]:
        provider = self.primary
        if hasattr(provider, "list_instruments"):
            return await provider.list_instruments()  # type: ignore[attr-defined]
        return []

    def _ordered(self) -> Sequence[MarketDataProvider]:
        return [self.primary, self.fallback] if self.primary.name != self.fallback.name else [self.primary]

    async def close(self) -> None:
        await asyncio.gather(self.primary.close(), self.fallback.close(), return_exceptions=True)
