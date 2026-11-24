"""Liquid universe discovery uses a single batch ticker call."""

from __future__ import annotations

import httpx

from profitra.config import get_settings
from profitra.market.providers import KrakenPublicProvider
from profitra.market.scanner import MarketScanner
from tests.conftest import fake_aggregator


async def test_kraken_ticker_uses_open_and_24h_volume(isolated_database):
    def handler(request: httpx.Request) -> httpx.Response:
        if "AssetPairs" in str(request.url):
            return httpx.Response(200, json={"error": [], "result": {
                "XXBTZUSD": {"wsname": "XBT/USD", "status": "online", "ordermin": "0.01"},
            }})
        return httpx.Response(200, json={"error": [], "result": {
            "XXBTZUSD": {
                "c": ["100", "0.1"], "o": ["90", "80"],
                "b": ["99", "0"], "a": ["101", "0"], "v": ["10", "1000"],
            },
        }})

    provider = KrakenPublicProvider(
        isolated_database, httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    tickers = await provider.get_tickers(["XBT/USD"])
    assert len(tickers) == 1
    assert tickers[0].change_pct == 25.0  # (100 - 80) / 80
    assert tickers[0].volume_24h == 1000.0
    await provider.close()


async def test_discover_ranks_by_volume(isolated_database):
    settings = get_settings()
    scanner = MarketScanner(fake_aggregator(), settings=settings)
    universe = await scanner.discover(limit=3, min_volume_24h=0)
    assert [t.symbol for t in universe] == ["XBT/USD", "ETH/USD", "SOL/USD"]
    assert all(t.volume_24h > 0 for t in universe)


async def test_scan_uses_discovered_universe(isolated_database):
    settings = get_settings()
    scanner = MarketScanner(fake_aggregator(), settings=settings)
    results = await scanner.scan(force=True)
    assert isinstance(results, list)
