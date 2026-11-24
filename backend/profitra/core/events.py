"""In-process async event bus.

Events are ephemeral notifications only. Everything that must survive a
restart is written to the database by the emitting component.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4

from profitra.core.logging import get_logger

logger = get_logger(__name__)


class EventType(StrEnum):
    SYSTEM_STARTED = "system.started"
    SYSTEM_PAUSED = "system.paused"
    SYSTEM_RESUMED = "system.resumed"
    SYSTEM_STOPPED = "system.stopped"
    EMERGENCY_STOP = "system.emergency_stop"
    COMPONENT_DEGRADED = "system.component_degraded"
    CRITICAL_ERROR = "system.critical_error"
    MARKET_SNAPSHOT = "market.snapshot"
    SCAN_COMPLETED = "market.scan_completed"
    OPPORTUNITY_FOUND = "market.opportunity"
    NEWS_ITEM = "news.item"
    AI_DECISION = "ai.decision"
    STRATEGY_ADMITTED = "strategy.admitted"
    STRATEGY_REJECTED = "strategy.rejected"
    TRADE_BLOCKED = "risk.trade_blocked"
    LIMIT_REACHED = "risk.limit_reached"
    ORDER_SUBMITTED = "execution.order_submitted"
    POSITION_OPENED = "portfolio.position_opened"
    POSITION_CLOSED = "portfolio.position_closed"
    AUDIT_REPORT = "audit.report"


@dataclass(frozen=True, slots=True)
class Event:
    type: EventType
    payload: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid4().hex)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


Handler = Callable[[Event], Awaitable[None]]


class EventBus:
    def __init__(self) -> None:
        self._handlers: dict[EventType, list[Handler]] = defaultdict(list)
        self._all: list[Handler] = []
        self._recent: list[Event] = []
        self._max_recent = 200
        self._lock = asyncio.Lock()

    def subscribe(self, *types: EventType) -> Callable[[Handler], Handler]:
        def decorator(handler: Handler) -> Handler:
            if types:
                for event_type in types:
                    self._handlers[event_type].append(handler)
            else:
                self._all.append(handler)
            return handler
        return decorator

    async def publish(self, event: Event) -> None:
        handlers: list[Handler] = [*self._handlers.get(event.type, []), *self._all]
        for handler in handlers:
            try:
                await handler(event)
            except Exception:  # pragma: no cover - defensive isolation
                logger.exception("event handler failed", extra={"event": event.type.value})
        async with self._lock:
            self._recent.append(event)
            del self._recent[:-self._max_recent]

    async def emit(self, event_type: EventType, **payload: Any) -> Event:
        event = Event(type=event_type, payload=payload)
        await self.publish(event)
        return event

    def recent(self, event_type: EventType | None = None, limit: int = 50) -> list[Event]:
        items: Iterable[Event] = self._recent
        if event_type is not None:
            items = (e for e in items if e.type == event_type)
        return list(items)[-limit:]
