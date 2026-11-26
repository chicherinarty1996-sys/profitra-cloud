"""Market data providers.

All endpoints used here are public and keyless. Kraken is the primary source;
Coinbase Exchange is a free fallback if Kraken is unavailable. Provider
selection is recorded so every stored price can be traced to its origin.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx

from profitra.config import Settings, get_settings
from profitra.core.errors import DataError, ProviderUnavailableError
from profitra.core.logging import get_logger
from profitra.core.utils import retry_async, safe_float
from profitra.market.ratelimit import TokenBucket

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


class KrakenPublicProvider:
    name = "kraken"
    BASE = "https://api.kraken.com/0/public"

    def __init__(self, settings: Settings | None = None, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings or get_settings()
        self._bucket = TokenBucket(self.settings.kraken_requests_per_minute)
        self._cache = _TTLCache()
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(15.0), headers={"User-Agent": "PROFITRA/0.1 (public data)"}
        )

    @staticmethod
    def _pair(symbol: str) -> str:
        return symbol.replace("/", "").upper()

    async def _get(self, endpoint: str, params: dict[str, Any], *, ttl: float = 5.0) -> dict[str, Any]:
        key = (endpoint, tuple(sorted(params.items())))
        cached = self._cache.get(key, ttl)
        if cached is not None:
            return cached

        async def call() -> dict[str, Any]:
            await self._bucket.acquire()
            try:
                response = await self._client.get(f"{self.BASE}/{endpoint}", params=params)
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise ProviderUnavailableError(f"Kraken request failed: {exc.__class__.__name__}") from exc
            payload = response.json()
            if payload.get("error"):
                raise DataError(f"Kraken error: {str(payload['error'])[:200]}")
            result = payload.get("result", {})
            self._cache.put(key, result)
            return result

        return await retry_async(call, attempts=2, base_delay=0.4,
                                 exceptions=(ProviderUnavailableError,))

    async def _asset_map(self) -> dict[str, str]:
        """Map wsname (XBT/USD) to Kraken REST key (XXBTZUSD)."""
        cached = self._cache.get(("asset_map",), 3600.0)
        if cached:
            return cached
        result = await self._get("AssetPairs", {}, ttl=3600.0)
        mapping = {
            str(data["wsname"]): key for key, data in result.items() if data.get("wsname")
        }
        self._cache.put(("asset_map",), mapping)
        return mapping

    async def get_tickers(self, symbols: list[str]) -> list[Ticker]:
        """Batch ticker request — Kraken accepts many pairs in one call."""
        if not symbols:
            return []
        mapping = await self._asset_map()
        selected = [s for s in symbols if s in mapping][:100]
        if not selected:
            return []
        result = await self._get("Ticker", {"pair": ",".join(self._pair(s) for s in selected)})
        inverse = {v: k for k, v in mapping.items()}
        tickers: list[Ticker] = []
        for key, data in result.items():
            symbol = inverse.get(key)
            if not symbol:
                continue
            last = safe_float(data["c"][0])
            bid = safe_float(data["b"][0])
            ask = safe_float(data["a"][0])
            # Kraken: 'o' = [today open, last-24h open]; 'c' = [last price, lot volume].
            close_prev = safe_float(data["o"][1]) or last
            tickers.append(Ticker(
                symbol=symbol, last=last, bid=bid, ask=ask,
                volume_24h=safe_float(data.get("v", [0, 0])[1]),
                change_pct=(last - close_prev) / close_prev * 100 if close_prev else 0.0,
                ts=datetime.now(UTC), source=self.name,
            ))
        return tickers

    async def get_ticker(self, symbol: str) -> Ticker:
        result = await self._get("Ticker", {"pair": self._pair(symbol)})
        data = next(iter(result.values()))
        last = safe_float(data["c"][0])
        bid = safe_float(data["b"][0])
        ask = safe_float(data["a"][0])
        close_prev = safe_float(data["o"][1]) or last
        return Ticker(
            symbol=symbol, last=last, bid=bid, ask=ask,
            volume_24h=safe_float(data.get("v", [0, 0])[1]),
            change_pct=(last - close_prev) / close_prev * 100 if close_prev else 0.0,
            ts=datetime.now(UTC), source=self.name,
        )

    async def get_candles(self, symbol: str, interval_minutes: int = 60, limit: int = 200) -> list[Candle]:
        result = await self._get("OHLC", {
            "pair": self._pair(symbol), "interval": interval_minutes,
        }, ttl=30.0)
        raw = next(iter(result.values()))
        candles = [
            Candle(
                open_time=datetime.fromtimestamp(int(row[0]), tz=UTC),
                open=safe_float(row[1]), high=safe_float(row[2]),
                low=safe_float(row[3]), close=safe_float(row[4]),
                volume=safe_float(row[6]),
            )
            for row in raw
        ]
        return candles[-limit:]

    async def list_instruments(self) -> list[dict[str, Any]]:
        result = await self._get("AssetPairs", {}, ttl=3600.0)
        instruments: list[dict[str, Any]] = []
        for key, data in result.items():
            symbol = data.get("wsname")
            if not symbol or "/" not in symbol:
                continue
            base, quote = symbol.split("/")
            instruments.append({
                "exchange": self.name, "symbol": symbol, "base": base, "quote": quote,
                "status": data.get("status", "online"),
                "min_order_size": safe_float((data.get("ordermin") or [0])[0])
                if isinstance(data.get("ordermin"), list) else safe_float(data.get("ordermin")),
                "price_precision": int(data.get("pair_decimals", 8)),
                "amount_precision": int(data.get("lot_decimals", 8)),
                "fee_pct": 0.26, "meta": {"altname": data.get("altname", ""), "rest_key": key},
            })
        return instruments

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class CoinbasePublicProvider:
    """Keyless public fallback. Symbol convention: XBT/USD -> XBT-USD."""

    name = "coinbase"
    BASE = "https://api.exchange.coinbase.com/products"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(15.0))
        self._cache = _TTLCache()

    @staticmethod
    def _product(symbol: str) -> str:
        return symbol.replace("/", "-").upper()

    async def _get(self, path: str, params: dict[str, Any] | None = None, *, ttl: float = 5.0) -> Any:
        key = (path, tuple(sorted((params or {}).items())))
        cached = self._cache.get(key, ttl)
        if cached is not None:
            return cached
        try:
            response = await self._client.get(f"{self.BASE}/{path}", params=params)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError(f"Coinbase request failed: {exc.__class__.__name__}") from exc
        result = response.json()
        self._cache.put(key, result)
        return result

    async def get_ticker(self, symbol: str) -> Ticker:
        data = await self._get(f"{self._product(symbol)}/ticker")
        last = safe_float(data.get("price"))
        ts_raw = data.get("time")
        try:
            ts = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
        except ValueError:
            ts = datetime.now(UTC)
        return Ticker(
            symbol=symbol, last=last, bid=safe_float(data.get("bid")), ask=safe_float(data.get("ask")),
            volume_24h=safe_float(data.get("volume_24h") or data.get("volume")),
            change_pct=0.0, ts=ts, source=self.name,
        )

    async def get_tickers(self, symbols: list[str]) -> list[Ticker]:
        """Fetch tickers concurrently — sequential calls make the cycle too slow."""
        out: list[Ticker] = []
        semaphore = asyncio.Semaphore(10)

        async def one(symbol: str) -> None:
            async with semaphore:
                try:
                    out.append(await self.get_ticker(symbol))
                except Exception as exc:  # noqa: BLE001 - skip unsupported products
                    logger.debug("coinbase ticker skipped", extra={
                        "symbol": symbol, "error": str(exc)[:100],
                    })

        await asyncio.gather(*(one(symbol) for symbol in symbols[:60]))
        return out

    async def list_instruments(self) -> list[dict[str, Any]]:
        products = await self._get("", {}, ttl=3600.0)
        out: list[dict[str, Any]] = []
        for item in products:
            if item.get("status") != "online":
                continue
            symbol = f"{item.get('base_currency')}/{item.get('quote_currency')}"
            out.append({
                "exchange": self.name, "symbol": symbol,
                "base": item.get("base_currency", ""), "quote": item.get("quote_currency", ""),
                "status": "online", "min_order_size": safe_float(item.get("base_min_size")),
                "price_precision": 8, "amount_precision": 8, "fee_pct": 0.6, "meta": {},
            })
        return out

    async def get_candles(self, symbol: str, interval_minutes: int = 60, limit: int = 200) -> list[Candle]:
        granularity = interval_minutes * 60
        raw = await self._get(f"{self._product(symbol)}/candles", {"granularity": granularity}, ttl=30.0)
        candles = [
            Candle(
                open_time=datetime.fromtimestamp(int(row[0]), tz=UTC),
                low=safe_float(row[1]), high=safe_float(row[2]), open=safe_float(row[3]),
                close=safe_float(row[4]), volume=safe_float(row[5]),
            )
            for row in raw
        ]
        return sorted(candles, key=lambda c: c.open_time)[-limit:]

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()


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
            from profitra.market.bybit_provider import BybitPublicProvider

            if self.settings.exchange_public == "bybit":
                primary = BybitPublicProvider(self.settings)
            elif self.settings.exchange_public == "coinbase":
                primary = CoinbasePublicProvider()
            else:
                primary = KrakenPublicProvider(self.settings)
        self.primary = primary
        self.fallback = fallback or CoinbasePublicProvider()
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
