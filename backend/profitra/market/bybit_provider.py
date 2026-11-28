"""Bybit public market data (free, keyless). Canonical symbols use BASE/QUOTE."""

from __future__ import annotations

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

_INTERVALS = {1: "1", 3: "3", 5: "5", 15: "15", 30: "30", 60: "60",
              120: "120", 240: "240", 360: "360", 720: "720", 1440: "D"}


class BybitPublicProvider:
    name = "bybit"
    BASE = "https://api.bybit.com/v5/market"
    PROXY_BASE = "https://profitra-bot.chicherinarty1996.workers.dev/proxy/bybit"

    def __init__(self, settings: Settings | None = None, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings or get_settings()
        self._cache = _TTLCache()
        self._bucket = TokenBucket(max(self.settings.bybit_requests_per_minute, 20))
        self.base = self.settings.bybit_public_proxy or self.BASE
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(15.0),
            proxy=self.settings.bybit_public_socks_proxy or None,
        )

    async def _get(self, path: str, params: dict[str, Any], *, ttl: float = 5.0) -> dict[str, Any]:
        key = (path, tuple(sorted(params.items())))
        cached = self._cache.get(key, ttl)
        if cached is not None:
            return cached

        async def call() -> dict[str, Any]:
            await self._bucket.acquire()
            try:
                response = await self._client.get(f"{self.base}/{path}", params=params)
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise ProviderUnavailableError(
                    f"Bybit request failed: HTTP {exc.response.status_code} "
                    f"{exc.response.text[:120]}"
                ) from exc
            except httpx.HTTPError as exc:
                raise ProviderUnavailableError(f"Bybit request failed: {exc.__class__.__name__}") from exc
            try:
                body = response.json()
            except ValueError as exc:
                raise ProviderUnavailableError(
                    f"Bybit proxy returned non-JSON ({response.status_code}): {response.text[:160]}"
                ) from exc
            if int(body.get("retCode", -1)) != 0:
                raise DataError(f"Bybit error: {str(body.get('retMsg'))[:150]}")
            result = dict(body.get("result") or {})
            self._cache.put(key, result)
            return result

        return await retry_async(call, attempts=2, base_delay=0.4,
                                 exceptions=(ProviderUnavailableError,))

    def _ticker_from(self, symbol: str, data: dict[str, Any], exchange_ts: object = None) -> Ticker:
        last = safe_float(data.get("lastPrice"))
        change = safe_float(data.get("price24hPcnt")) * 100
        ts = datetime.now(UTC)
        try:
            if exchange_ts is not None and int(exchange_ts) > 0:
                candidate = datetime.fromtimestamp(int(exchange_ts) / 1000, tz=UTC)
                if candidate <= ts:
                    ts = candidate
        except (TypeError, ValueError):
            pass
        return Ticker(
            symbol=from_exchange_symbol(symbol, "bybit"),
            last=last, bid=safe_float(data.get("bid1Price")),
            ask=safe_float(data.get("ask1Price")),
            # Rank liquidity by quote turnover, not base-asset units.
            volume_24h=safe_float(data.get("turnover24h")) or safe_float(data.get("volume24h")),
            change_pct=change, ts=ts, source=self.name,
        )

    async def get_tickers(self, symbols: list[str]) -> list[Ticker]:
        """One batch call returns all spot tickers; filter locally."""
        result = await self._get("tickers", {"category": self.settings.bybit_category})
        wanted = {exchange_symbol(s, "bybit") for s in symbols}
        out: list[Ticker] = []
        for row in result.get("list") or []:
            if wanted and row.get("symbol") not in wanted:
                continue
            out.append(self._ticker_from(
                str(row.get("symbol", "")), row, result.get("ts")
            ))
        return out

    async def get_ticker(self, symbol: str) -> Ticker:
        ticker_symbol = exchange_symbol(symbol, "bybit")
        result = await self._get("tickers", {"category": self.settings.bybit_category, "symbol": ticker_symbol})
        rows = result.get("list") or []
        if not rows:
            raise DataError(f"no Bybit ticker for {ticker_symbol}")
        return self._ticker_from(ticker_symbol, rows[0], result.get("ts"))

    async def get_candles(self, symbol: str, interval_minutes: int = 60, limit: int = 200) -> list[Candle]:
        interval = _INTERVALS.get(interval_minutes, "60")
        ticker_symbol = exchange_symbol(symbol, "bybit")
        result = await self._get("kline", {
            "category": self.settings.bybit_category, "symbol": ticker_symbol,
            "interval": interval, "limit": min(limit, 1000),
        }, ttl=30.0)
        rows = result.get("list") or []
        candles = [
            Candle(
                open_time=datetime.fromtimestamp(int(row[0]) / 1000, tz=UTC),
                open=safe_float(row[1]), high=safe_float(row[2]),
                low=safe_float(row[3]), close=safe_float(row[4]),
                volume=safe_float(row[5]),
            )
            for row in rows
        ]
        candles.sort(key=lambda c: c.open_time)
        return candles[-limit:]

    async def list_instruments(self) -> list[dict[str, Any]]:
        result = await self._get("instruments-info", {
            "category": self.settings.bybit_category, "limit": 1000,
        }, ttl=3600.0)
        out: list[dict[str, Any]] = []
        for item in result.get("list") or []:
            if item.get("status") != "Trading":
                continue
            canonical = from_exchange_symbol(item.get("symbol", ""), "bybit")
            if "/" not in canonical:
                continue
            base, quote = canonical.split("/", 1)
            out.append({
                "exchange": self.name, "symbol": canonical, "base": base, "quote": quote,
                "status": "online", "min_order_size": safe_float(
                    (item.get("lotSizeFilter") or {}).get("minOrderQty")),
                "price_precision": int((item.get("priceFilter") or {}).get("priceScale", 8)),
                "amount_precision": int((item.get("lotSizeFilter") or {}).get("qtyScale", 8)),
                "fee_pct": self.settings.fee_pct,
                "meta": {
                    "bybit_symbol": item.get("symbol", ""),
                    "min_order_amount": safe_float(
                        (item.get("lotSizeFilter") or {}).get("minOrderAmt")),
                },
            })
        return out

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
