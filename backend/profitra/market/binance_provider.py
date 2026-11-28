"""Public Binance market data (free, keyless, works from GitHub Actions).

Uses the public market-data-only domain `data-api.binance.vision`, which is
reachable from US runners. No keys, no signed requests, no orders.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import httpx

from profitra.config import Settings, get_settings
from profitra.core.errors import DataError, ProviderUnavailableError
from profitra.core.logging import get_logger
from profitra.core.utils import retry_async, safe_float
from profitra.exchanges.symbols import exchange_symbol, from_exchange_symbol
from profitra.market.providers import Candle, Ticker, _TTLCache
from profitra.market.ratelimit import TokenBucket

logger = get_logger(__name__)

_INTERVALS = {1: "1m", 3: "3m", 5: "5m", 15: "15m", 30: "30m", 60: "1h",
              120: "2h", 240: "4h", 360: "6h", 720: "12h", 1440: "1d"}


class BinancePublicProvider:
    name = "binance"
    BASE = "https://data-api.binance.vision/api/v3"

    def __init__(self, settings: Settings | None = None, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings or get_settings()
        self._cache = _TTLCache()
        self._bucket = TokenBucket(max(self.settings.bybit_requests_per_minute, 20))
        self.base = os.getenv("PROFITRA_BINANCE_PUBLIC_BASE", self.BASE).rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(15.0))

    async def _get(self, path: str, params: dict[str, Any], *, ttl: float = 5.0) -> Any:
        key = (path, tuple(sorted(params.items())))
        cached = self._cache.get(key, ttl)
        if cached is not None:
            return cached

        async def call() -> Any:
            await self._bucket.acquire()
            try:
                response = await self._client.get(f"{self.base}/{path}", params=params)
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise ProviderUnavailableError(
                    f"Binance request failed: HTTP {exc.response.status_code} "
                    f"{exc.response.text[:120]}"
                ) from exc
            except httpx.HTTPError as exc:
                raise ProviderUnavailableError(f"Binance request failed: {exc.__class__.__name__}") from exc
            try:
                body = response.json()
            except ValueError as exc:
                raise ProviderUnavailableError(
                    f"Binance returned non-JSON ({response.status_code}): {response.text[:160]}"
                ) from exc
            if isinstance(body, dict) and body.get("code", 0) not in (0, None):
                raise DataError(f"Binance error: {str(body.get('msg'))[:150]}")
            self._cache.put(key, body)
            return body

        return await retry_async(call, attempts=2, base_delay=0.4,
                                 exceptions=(ProviderUnavailableError,))

    def _ticker_from(self, data: dict[str, Any]) -> Ticker:
        exchange = str(data.get("symbol", ""))
        return Ticker(
            symbol=from_exchange_symbol(exchange, "binance"),
            last=safe_float(data.get("lastPrice")),
            bid=safe_float(data.get("bidPrice")),
            ask=safe_float(data.get("askPrice")),
            volume_24h=safe_float(data.get("volume")),
            change_pct=safe_float(data.get("priceChangePercent")),
            ts=datetime.now(UTC), source=self.name,
        )

    async def get_tickers(self, symbols: list[str]) -> list[Ticker]:
        rows = await self._get("ticker/24hr", {}, ttl=5.0)
        wanted = {exchange_symbol(s, "binance") for s in symbols}
        return [
            self._ticker_from(row) for row in rows or []
            if (not wanted or str(row.get("symbol")) in wanted)
        ]

    async def get_ticker(self, symbol: str) -> Ticker:
        ticker_symbol = exchange_symbol(symbol, "binance")
        result = await self._get("ticker/24hr", {"symbol": ticker_symbol})
        if isinstance(result, dict) and result.get("symbol"):
            return self._ticker_from(result)
        if isinstance(result, list) and result:
            return self._ticker_from(result[0])
        raise DataError(f"no Binance ticker for {ticker_symbol}")

    async def get_candles(self, symbol: str, interval_minutes: int = 60, limit: int = 200) -> list[Candle]:
        interval = _INTERVALS.get(interval_minutes, "1h")
        ticker_symbol = exchange_symbol(symbol, "binance")
        rows = await self._get("klines", {
            "symbol": ticker_symbol, "interval": interval, "limit": min(limit, 1000),
        }, ttl=30.0)
        candles = [
            Candle(
                open_time=datetime.fromtimestamp(int(row[0]) / 1000, tz=UTC),
                open=safe_float(row[1]), high=safe_float(row[2]),
                low=safe_float(row[3]), close=safe_float(row[4]),
                volume=safe_float(row[5]),
            )
            for row in rows or []
        ]
        candles.sort(key=lambda c: c.open_time)
        return candles[-limit:]

    async def list_instruments(self) -> list[dict[str, Any]]:
        result = await self._get("exchangeInfo", {}, ttl=3600.0)
        out: list[dict[str, Any]] = []
        for row in (result or {}).get("symbols", []):
            if str(row.get("status", "")).upper() != "TRADING":
                continue
            quote = str(row.get("quoteAsset", ""))
            if quote not in ("USDT", "USDC", "USD", "EUR"):
                continue
            out.append({
                "symbol": f"{row.get('baseAsset')}/{quote}",
                "status": "online", "exchange": self.name,
            })
        return out

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
