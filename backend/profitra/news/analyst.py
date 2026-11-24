"""News Analyst: ingestion, relevance, conservative sentiment, untrusted-data handling."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select

from profitra.config import Settings, get_settings
from profitra.core.events import EventBus, EventType
from profitra.core.logging import get_logger
from profitra.db.base import session_scope
from profitra.db.models import NewsItem
from profitra.db.repositories import EventRepository
from profitra.news.sanitizer import llm_envelope
from profitra.news.sources import RSSNewsSource

logger = get_logger(__name__)

POSITIVE = ("surge", "rally", "gain", "bullish", "growth", "adoption", "approve", "record",
            "upgrade", "inflow", "breakout", "strong", "positive", "rise", "soar")
NEGATIVE = ("crash", "plunge", "bearish", "decline", "loss", "reject", "hack", "exploit",
            "lawsuit", "ban", "selloff", "drop", "weak", "negative", "risk", "fall")

SYMBOL_KEYWORDS: dict[str, tuple[str, ...]] = {
    "XBT/USD": ("bitcoin", "btc", "xbt"),
    "ETH/USD": ("ethereum", "eth", "ether"),
    "SOL/USD": ("solana", "sol"),
}

# Optional LLM enrichment: (untrusted_envelope) -> {"sentiment": ..., "summary": ...}
LLMEnricher = Callable[[str], Awaitable[dict[str, Any]]]


class NewsAnalyst:
    def __init__(
        self,
        source: RSSNewsSource | None = None,
        bus: EventBus | None = None,
        settings: Settings | None = None,
        llm_enricher: LLMEnricher | None = None,
    ) -> None:
        self.source = source or RSSNewsSource(settings)
        self.bus = bus or EventBus()
        self.settings = settings or get_settings()
        self.llm_enricher = llm_enricher
        self._last_items: list[dict[str, Any]] = []

    @property
    def last_items(self) -> list[dict[str, Any]]:
        return list(self._last_items)

    async def run(self, *, enrich_top: int = 3) -> list[dict[str, Any]]:
        if not self.settings.news_enabled:
            return []
        drafts = await self.source.fetch_all()
        stored: list[dict[str, Any]] = []
        async with session_scope() as session:
            for draft in drafts:
                if await session.scalar(select(NewsItem).where(NewsItem.url == draft.url)):
                    continue
                text = f"{draft.title} {draft.summary}".lower()
                relevance = max(
                    (sum(1 for kw in keywords if kw in text) / len(keywords) for keywords in SYMBOL_KEYWORDS.values()),
                    default=0.0,
                )
                hits_p = sum(1 for word in POSITIVE if word in text)
                hits_n = sum(1 for word in NEGATIVE if word in text)
                sentiment = {
                    "score": round((hits_p - hits_n) / max(hits_p + hits_n, 1), 3),
                    "positive_hits": hits_p, "negative_hits": hits_n,
                    "method": "deterministic_lexicon",
                }
                row = NewsItem(
                    source=draft.source, url=draft.url, title=draft.title,
                    summary=draft.summary, published_at=draft.published_at,
                    content_hash=draft.content_hash, relevance=round(relevance, 3),
                    sentiment=sentiment,
                    verified=False,  # never present unverified external claims as fact
                    raw={**draft.raw, "injection_detected": draft.injection_detected},
                )
                session.add(row)
                await session.flush()
                item = {
                    "id": row.id, "title": row.title, "source": row.source,
                    "url": row.url, "published_at": row.published_at,
                    "relevance": row.relevance, "sentiment": sentiment,
                    "injection_detected": draft.injection_detected, "verified": False,
                }
                stored.append(item)
            await EventRepository(session).ai_activity(
                module="NewsAnalyst", action=f"processed {len(stored)} new items",
                detail={"feeds": len(self.settings.news_source_list)},
            )

        top = sorted(stored, key=lambda x: x["relevance"], reverse=True)[:enrich_top]
        if self.llm_enricher:
            for item in top:
                if item["injection_detected"]:
                    logger.warning("news item skipped for LLM: injection detected", extra={"id": item["id"]})
                    continue
                try:
                    envelope = llm_envelope(f"{item['title']}. {item.get('summary') or ''}",
                                            source=item["source"])
                    enriched = await self.llm_enricher(envelope)
                    if isinstance(enriched, dict):
                        item["llm_sentiment"] = enriched.get("sentiment")
                        item["llm_summary"] = str(enriched.get("summary", ""))[:300]
                except Exception as exc:  # noqa: BLE001 - LLM failure must not block news ingestion
                    logger.warning("LLM news enrichment failed", extra={"error": str(exc)[:120]})

        self._last_items = stored[:30]
        for item in self._last_items[:5]:
            if item["relevance"] > 0.5:
                await self.bus.emit(EventType.NEWS_ITEM, **item)
        return self._last_items
