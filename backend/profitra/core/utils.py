"""Small deterministic helpers shared across modules."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TypeVar

T = TypeVar("T")


def utcnow() -> datetime:
    return datetime.now(UTC)


def ensure_aware(value: datetime) -> datetime:
    """SQLite drops timezone info; normalise before any arithmetic."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def to_decimal(value: object) -> Decimal:
    return Decimal(str(value))


def q(value: float | Decimal, places: int = 8) -> Decimal:
    quantum = Decimal(1).scaleb(-places)
    return to_decimal(value).quantize(quantum, rounding=ROUND_HALF_UP)


def safe_float(value: object, default: float = 0.0) -> float:
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


async def retry_async(
    func: Callable[[], Awaitable[T]],
    *,
    attempts: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    exceptions: tuple[type[BaseException], ...] = (Exception,),
) -> T:
    """Exponential backoff with jitter-free, bounded delays."""
    last: BaseException | None = None
    for attempt in range(attempts):
        try:
            return await func()
        except exceptions as exc:  # noqa: BLE001 - intentionally broad, re-raised below
            last = exc
            if attempt + 1 < attempts:
                await asyncio.sleep(min(base_delay * (2**attempt), max_delay))
    assert last is not None
    raise last


def chunked(items: list[T], size: int) -> Iterable[list[T]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]
