"""Bybit routing: symbol mapping, public data and trade-only private adapter."""

from __future__ import annotations

import json

import httpx
import pytest

from profitra.core.errors import OrderError
from profitra.exchanges.bybit import BybitPrivateAdapter
from profitra.exchanges.symbols import canonical_symbol, exchange_symbol
from profitra.market.bybit_provider import BybitPublicProvider


def test_symbol_mapping():
    assert canonical_symbol("XBT/USD") == "BTC/USD"
    assert canonical_symbol("BTCUSDT") == "BTC/USDT"
    assert exchange_symbol("XBT/USD", "bybit") == "BTCUSDT"
    assert exchange_symbol("BTC/USDT", "bybit") == "BTCUSDT"
    assert exchange_symbol("XBT/USD", "kraken") == "XBTUSD"


async def test_bybit_public_parsing(isolated_database):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/tickers"):
            return httpx.Response(200, json={"retCode": 0, "result": {"list": [{
                "symbol": "BTCUSDT", "lastPrice": "60000.5", "bid1Price": "59999",
                "ask1Price": "60001", "volume24h": "1234.5", "price24hPcnt": "0.0234",
            }]}})
        if path.endswith("/kline"):
            return httpx.Response(200, json={"retCode": 0, "result": {"list": [
                ["1700000000000", "100", "110", "90", "105", "12.5", "1200"],
                ["1700003600000", "105", "115", "100", "110", "13.5", "1300"],
            ]}})
        return httpx.Response(200, json={"retCode": 0, "result": {"list": [{
            "symbol": "BTCUSDT", "status": "Trading",
            "lotSizeFilter": {"minOrderQty": "0.001", "qtyScale": 3},
            "priceFilter": {"priceScale": 2},
        }]}})

    provider = BybitPublicProvider(
        isolated_database, httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    ticker = await provider.get_ticker("XBT/USD")
    assert ticker.symbol == "BTC/USDT"
    assert ticker.last == 60000.5
    assert ticker.change_pct == pytest.approx(2.34)
    candles = await provider.get_candles("BTC/USDT", 60, 10)
    assert len(candles) == 2 and candles[0].close == 105
    instruments = await provider.list_instruments()
    assert instruments[0]["symbol"] == "BTC/USDT"
    await provider.close()


async def test_private_adapter_requires_keys():
    adapter = BybitPrivateAdapter(api_key="", api_secret="", enabled=True)
    with pytest.raises(OrderError):
        await adapter.balances()


async def test_private_adapter_orders_are_trade_only():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.headers.get("X-BAPI-API-KEY") == "key"
        assert request.headers.get("X-BAPI-SIGN")
        if request.url.path.endswith("/order/create"):
            body = json.loads(request.content)
            assert body["category"] == "spot"
            assert body["side"] == "Buy"
            assert body["orderLinkId"] == "intent-1"
            return httpx.Response(200, json={"retCode": 0, "result": {"orderId": "bybit-1"}})
        if request.url.path.endswith("/wallet-balance"):
            return httpx.Response(200, json={"retCode": 0, "result": {
                "list": [{"coin": [{"coin": "USDT", "walletBalance": "125.5"}]}]
            }})
        return httpx.Response(200, json={"retCode": 0, "result": {"list": []}})

    adapter = BybitPrivateAdapter(
        api_key="key", api_secret="secret", enabled=True, testnet=True,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    record = await adapter.place_order(
        symbol="XBT/USD", side="BUY", amount=0.001,
        reference_price=60000, idempotency_key="intent-1",
    )
    assert record["exchange_order_id"] == "bybit-1"
    assert adapter.testnet and "testnet" in adapter.base
    balances = await adapter.balances()
    assert balances["USDT"] == 125.5
    assert all("withdraw" not in path.lower() for path in calls)
    await adapter.close()


async def test_private_adapter_routes_signed_requests_through_bridge():
    relayed: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/relay"
        payload = json.loads(request.content)
        relayed.append(payload)
        assert payload["token"] == "bridge-token"
        if "/wallet-balance?" in payload["url"]:
            assert payload["headers"]["X-BAPI-API-KEY"] == "key"
            assert payload["headers"]["X-BAPI-SIGN"]
            inner = {
                "retCode": 0,
                "result": {"list": [{"coin": [{"coin": "USDT", "walletBalance": "7.25"}]}]},
            }
        else:
            inner = {"retCode": 0, "result": {"timeNano": "1795719449000000000"}}
        return httpx.Response(200, json={
            "statusCode": 200,
            "body": json.dumps({"status_code": 200, "text": json.dumps(inner)}),
        })

    adapter = BybitPrivateAdapter(
        api_key="key", api_secret="secret", enabled=True, testnet=True,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        bridge_url="https://relay.example/relay", bridge_token="bridge-token",
    )
    balances = await adapter.balances()
    assert balances["USDT"] == 7.25
    assert any("/wallet-balance?" in item["url"] for item in relayed)
    assert any(item["url"].endswith("/market/time") for item in relayed)
    assert all(item["method"] == "GET" for item in relayed)
    await adapter.close()
