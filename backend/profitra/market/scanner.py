"""Market Scanner: periodic, rate-limited scan and opportunity ranking."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from profitra.config import Settings, get_settings
from profitra.core.errors import DataError
from profitra.core.events import EventBus, EventType
from profitra.core.logging import get_logger
from profitra.db.base import session_scope
from profitra.db.models import MarketSnapshot
from profitra.db.repositories import EventRepository, MarketRepository
from profitra.market.analyst import Analysis, MarketAnalyst
from profitra.market.providers import MarketDataAggregator, Ticker

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Opportunity:
    symbol: str
    direction: str  # LONG or SHORT (SHORT is paper-only; no leverage in LIVE)
    score: float
    confidence: float
    ticker: Ticker
    analysis: Analysis

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol, "direction": self.direction,
            "score": round(self.score, 4), "confidence": round(self.confidence, 4),
            "ticker": {k: (v.isoformat() if isinstance(v, datetime) else v)
                       for k, v in self.ticker.as_dict().items()},
            "analysis": self.analysis.as_dict(),
        }


class MarketScanner:
    def __init__(
        self,
        aggregator: MarketDataAggregator,
        analyst: MarketAnalyst | None = None,
        bus: EventBus | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.data = aggregator
        self.analyst = analyst or MarketAnalyst()
        self.bus = bus or EventBus()
        self.settings = settings or get_settings()
        self._last_scan: float = 0.0
        self._last_results: list[Opportunity] = []
        self._lock = asyncio.Lock()

    @property
    def last_results(self) -> list[Opportunity]:
        return list(self._last_results)

    async def discover(self, limit: int | None = None, *, min_volume_24h: float = 50_000.0) -> list[Ticker]:
        """Rank the liquid spot universe using one batch ticker call."""
        instruments = await self.data.list_instruments()
        candidates = [
            str(item["symbol"]) for item in instruments
            if str(item.get("status", "online")) == "online"
            and "/" in str(item.get("symbol", ""))
            and str(item["symbol"]).split("/")[1] in ("USD", "USDT", "EUR")
            and ".d" not in str(item["symbol"])
        ]
        tickers = await self.data.get_tickers(candidates)
        liquid = [t for t in tickers if t.volume_24h >= min_volume_24h and t.ask > 0]
        liquid.sort(key=lambda t: t.volume_24h, reverse=True)
        cap = limit or self.settings.market_universe_size or len(liquid)
        return liquid[:cap]

    async def scan(
        self,
        symbols: list[str] | None = None,
        *,
        min_score: float = 0.35,
        min_confidence: float = 0.30,
        min_volume_24h: float = 50_000.0,
        force: bool = False,
    ) -> list[Opportunity]:
        """Run a full scan. Idempotent within the configured interval unless forced."""
        async with self._lock:
            interval = self.settings.market_scan_interval_seconds
            if not force and time.monotonic() - self._last_scan < interval:
                return list(self._last_results)
            start = time.monotonic()
            ticker_map: dict[str, Ticker] = {}
            if symbols is None:
                if self.settings.market_universe_auto:
                    universe = await self.discover(self.settings.market_universe_size,
                                                   min_volume_24h=min_volume_24h)
                    ticker_map = {t.symbol: t for t in universe}
                    symbols = list(ticker_map)[:self.settings.market_candidates_per_cycle]
                else:
                    symbols = list(self.settings.manual_symbol_list)
            opportunities: list[Opportunity] = []
            errors: list[str] = []
            candle_map: dict[str, list] = {}

            async def load_candles(symbol: str) -> None:
                try:
                    candle_map[symbol] = await self.data.get_candles(
                        symbol, interval_minutes=60, limit=80
                    )
                except Exception as exc:  # noqa: BLE001 - handled by _scan_one
                    logger.debug("candles prefetch failed", extra={
                        "symbol": symbol, "error": str(exc)[:100],
                    })

            await asyncio.gather(*(load_candles(symbol) for symbol in symbols))

            for symbol in symbols:
                try:
                    opportunity = await self._scan_one(
                        symbol, min_score, min_confidence, min_volume_24h,
                        ticker=ticker_map.get(symbol),
                        candles=candle_map.get(symbol),
                    )
                    if opportunity is not None:
                        opportunities.append(opportunity)
                except Exception as exc:  # noqa: BLE001 - one bad symbol must not kill the scan
                    errors.append(f"{symbol}: {exc.__class__.__name__}")
                    logger.warning("symbol scan failed", extra={"symbol": symbol, "error": str(exc)[:120]})

            opportunities.sort(key=lambda o: o.confidence * abs(o.score), reverse=True)
            self._last_results = opportunities[:10]
            self._last_scan = time.monotonic()

            await self.bus.emit(
                EventType.SCAN_COMPLETED,
                instruments=len(symbols), opportunities=len(opportunities),
                errors=errors, duration_ms=int((time.monotonic() - start) * 1000),
            )
            for opportunity in self._last_results[:3]:
                await self.bus.emit(EventType.OPPORTUNITY_FOUND, **opportunity.as_dict())

            await self._record_activity(len(symbols), len(opportunities), errors,
                                        int((time.monotonic() - start) * 1000))
            return list(self._last_results)

    async def _scan_one(
        self, symbol: str, min_score: float, min_confidence: float, min_volume: float,
        *, ticker: Ticker | None = None, candles: list | None = None,
    ) -> Opportunity | None:
        ticker = ticker or await self.data.get_ticker(symbol)
        if candles is None:
            candles = await self.data.get_candles(symbol, interval_minutes=60, limit=80)
        if len(candles) < 20:
            raise DataError(f"insufficient history for {symbol}: {len(candles)} candles")
        analysis = self.analyst.analyze(symbol, candles, ticker)

        fresh = (datetime.now(UTC) - ticker.ts).total_seconds() < 300
        async with session_scope() as session:
            repo = MarketRepository(session)
            await repo.upsert_instrument({
                "exchange": ticker.source, "symbol": symbol,
                "base": symbol.split("/")[0], "quote": symbol.split("/")[-1],
                "fee_pct": self.settings.fee_pct,
            })
            await repo.save_candles(symbol, 60, [c.as_dict() for c in candles])
            session.add(MarketSnapshot(
                instrument_id=(await repo.instrument(symbol, ticker.source)).id,
                ts=ticker.ts, bid=ticker.bid, ask=ticker.ask, last=ticker.last,
                volume_24h=ticker.volume_24h, change_pct=ticker.change_pct,
                spread_pct=ticker.spread_pct, source=ticker.source,
                raw={"analysis": analysis.as_dict()},
            ))

        await self.bus.emit(EventType.MARKET_SNAPSHOT, **ticker.as_dict(), analysis=analysis.as_dict())

        if (
            fresh
            and abs(analysis.score) >= min_score
            and analysis.confidence >= min_confidence
            and ticker.volume_24h >= min_volume
            and ticker.spread_pct < 1.0
        ):
            return Opportunity(
                symbol=symbol,
                direction="LONG" if analysis.score > 0 else "SHORT",
                score=analysis.score, confidence=analysis.confidence,
                ticker=ticker, analysis=analysis,
            )
        return None

    async def _record_activity(
        self, instruments: int, opportunities: int, errors: list[str], duration_ms: int
    ) -> None:
        async with session_scope() as session:
            await EventRepository(session).activity(
                module="MarketScanner", action=f"scanned {instruments} instruments",
                detail={"opportunities": opportunities, "errors": errors},
                status="OK" if not errors else "PARTIAL", duration_ms=duration_ms,
            )
