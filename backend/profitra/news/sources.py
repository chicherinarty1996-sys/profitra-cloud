"""Free, keyless news sources. Stores source URL and publication time for every item."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from defusedxml import ElementTree as ET

from profitra.config import Settings, get_settings
from profitra.core.logging import get_logger
from profitra.news.sanitizer import sanitize_external_text

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class NewsDraft:
    source: str
    url: str
    title: str
    summary: str
    published_at: datetime | None
    content_hash: str
    injection_detected: bool
    raw: dict[str, Any]


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None


def _text(node: ET.Element | None) -> str:
    if node is None or not node.text:
        return ""
    return sanitize_external_text(node.text, max_length=2000).text


def parse_rss(xml: str, feed_url: str) -> list[NewsDraft]:
    root = ET.fromstring(xml)
    channel = root.find("channel")
    items = channel.findall("item") if channel is not None else root.findall(".//item")
    drafts: list[NewsDraft] = []
    for item in items[:30]:
        title = _text(item.find("title"))
        url = _text(item.find("link"))
        summary = _text(item.find("description"))
        if not title or not url:
            continue
        combined = sanitize_external_text(title + " " + summary, max_length=4000)
        drafts.append(NewsDraft(
            source=feed_url, url=url, title=title, summary=summary,
            published_at=_parse_date(_text(item.find("pubDate"))),
            content_hash=hashlib.sha256(f"{title}|{url}".encode()).hexdigest(),
            injection_detected=combined.injection_detected,
            raw={"feed": feed_url},
        ))
    return drafts


class RSSNewsSource:
    def __init__(self, settings: Settings | None = None, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings or get_settings()
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(12.0), follow_redirects=True,
            headers={"User-Agent": "PROFITRA/0.1 (news reader)"},
        )

    async def fetch_all(self) -> list[NewsDraft]:
        drafts: list[NewsDraft] = []
        for url in self.settings.news_source_list:
            try:
                response = await self._client.get(url)
                response.raise_for_status()
                drafts.extend(parse_rss(response.text, url))
            except Exception as exc:  # noqa: BLE001 - keep one broken feed from blocking others
                logger.warning("news feed failed", extra={"source": url, "error": str(exc)[:120]})
        return drafts

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
