"""Public Binance data provider used by GitHub Actions (no keys, no network)."""

from __future__ import annotations

import httpx

from profitra.market.binance_provider import BinancePublicProvider


def _client() -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("ticker/24hr"):
            symbol = request.url.params.get("symbol")
            row = {
                "symbol": symbol or "BTCUSDT", "lastPrice": "100.5",
                "bidPrice": "100.4", "askPrice": "100.6",
                "volume": "1234", "priceChangePercent": "2.5",
            }
            return httpx.Response(200, json=row if symbol else [row])
        if path.endswith("klines"):
            return httpx.Response(200, json=[
                [1700000002000, "102", "103", "101", "102", "10"],
                [1700000001000, "101", "102", "100", "101", "12"],
            ])
        if path.endswith("exchangeInfo"):
            return httpx.Response(200, json={"symbols": [
                {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "status": "TRADING"},
                {"symbol": "BTCUSD", "baseAsset": "BTC", "quoteAsset": "USD", "status": "BREAK"},
            ]})
        return httpx.Response(404, text="not found")

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_binance_ticker_and_candles():
    provider = BinancePublicProvider(client=_client())
    try:
        ticker = await provider.get_ticker("BTC/USDT")
        assert ticker.symbol == "BTC/USDT"
        assert ticker.last == 100.5
        assert ticker.change_pct == 2.5
        candles = await provider.get_candles("BTC/USDT", 60, 10)
        assert [c.close for c in candles] == [101, 102]
    finally:
        await provider.close()


async def test_binance_instruments_filtered():
    provider = BinancePublicProvider(client=_client())
    try:
        instruments = await provider.list_instruments()
        assert [i["symbol"] for i in instruments] == ["BTC/USDT"]
    finally:
        await provider.close()
