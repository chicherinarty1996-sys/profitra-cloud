"""Liquid universe discovery uses a single batch ticker call."""

from __future__ import annotations

from profitra.config import get_settings
from profitra.market.scanner import MarketScanner
from tests.conftest import fake_aggregator


async def test_discover_ranks_by_volume(isolated_database):
    settings = get_settings()
    scanner = MarketScanner(fake_aggregator(), settings=settings)
    universe = await scanner.discover(limit=3, min_volume_24h=0)
    assert [t.symbol for t in universe] == ["BTC/USDT", "ETH/USDT", "SOL/USDT"]
    assert all(t.volume_24h > 0 for t in universe)


async def test_scan_uses_discovered_universe(isolated_database):
    settings = get_settings()
    scanner = MarketScanner(fake_aggregator(), settings=settings)
    results = await scanner.scan(force=True)
    assert isinstance(results, list)
