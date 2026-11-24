"""Data access layer. No business logic lives here."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Generic, TypeVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from profitra.core.utils import ensure_aware
from profitra.db import models as m
from profitra.db.base import Base

T = TypeVar("T", bound=Base)


class Repository(Generic[T]):
    def __init__(self, session: AsyncSession, model: type[T]) -> None:
        self.session = session
        self.model = model

    async def get(self, pk: Any) -> T | None:
        return await self.session.get(self.model, pk)

    async def list(self, *, limit: int = 100, offset: int = 0) -> Sequence[T]:
        stmt = select(self.model).limit(limit).offset(offset)
        return (await self.session.scalars(stmt)).all()

    async def add(self, entity: T) -> T:
        self.session.add(entity)
        await self.session.flush()
        return entity


class EventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def system_event(self, level: str, event: str, message: str, **details: Any) -> m.SystemEvent:
        row = m.SystemEvent(level=level, event=event, message=message, details=details)
        self.session.add(row)
        await self.session.flush()
        return row

    async def ai_activity(
        self, module: str, action: str, *, status: str = "OK",
        detail: dict[str, Any] | None = None, duration_ms: int = 0,
    ) -> m.AIActivity:
        row = m.AIActivity(
            module=module, action=action, status=status, detail=detail or {}, duration_ms=duration_ms
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def risk_event(
        self, event_type: str, decision: str, reason: str, *,
        order_intent_id: str | None = None, details: dict[str, Any] | None = None,
    ) -> m.RiskEvent:
        row = m.RiskEvent(
            event_type=event_type, decision=decision, reason=reason,
            order_intent_id=order_intent_id, details=details or {},
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def audit(
        self, actor: str, action: str, *, target: str = "",
        before: dict[str, Any] | None = None, after: dict[str, Any] | None = None,
        outcome: str = "OK",
    ) -> m.AuditLog:
        row = m.AuditLog(
            actor=actor, action=action, target=target, before=before or {},
            after=after or {}, outcome=outcome,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def recent(self, model: type[T], limit: int = 50) -> Sequence[T]:
        stmt = select(model).order_by(model.id.desc()).limit(limit)  # type: ignore[attr-defined]
        return (await self.session.scalars(stmt)).all()


class MarketRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def instrument(self, symbol: str, exchange: str = "kraken") -> m.MarketInstrument | None:
        stmt = select(m.MarketInstrument).where(
            m.MarketInstrument.symbol == symbol,
            m.MarketInstrument.exchange == exchange,
        )
        return await self.session.scalar(stmt)

    async def upsert_instrument(self, data: dict[str, Any]) -> m.MarketInstrument:
        row = await self.instrument(data["symbol"], data.get("exchange", "kraken"))
        if row is None:
            row = m.MarketInstrument(**data)
            self.session.add(row)
        else:
            for key, value in data.items():
                setattr(row, key, value)
        await self.session.flush()
        return row

    async def candles(
        self, symbol: str, interval: int, *, since: datetime | None = None,
        limit: int = 1000, exchange: str = "kraken",
    ) -> Sequence[m.MarketCandle]:
        stmt = (
            select(m.MarketCandle)
            .join(m.MarketInstrument)
            .where(
                m.MarketInstrument.symbol == symbol,
                m.MarketInstrument.exchange == exchange,
                m.MarketCandle.interval == interval,
            )
            .order_by(m.MarketCandle.open_time.asc())
            .limit(limit)
        )
        if since is not None:
            stmt = stmt.where(m.MarketCandle.open_time >= since)
        return (await self.session.scalars(stmt)).all()

    async def save_candles(self, symbol: str, interval: int, candles: Sequence[dict[str, Any]]) -> int:
        instrument = await self.instrument(symbol)
        if instrument is None:
            instrument = await self.upsert_instrument({
                "exchange": "kraken", "symbol": symbol,
                "base": symbol.split("/")[0], "quote": symbol.split("/")[-1],
            })
        existing = {
            ensure_aware(c.open_time) for c in await self.candles(symbol, interval, limit=100_000)
        }
        added = 0
        for candle in candles:
            open_time = ensure_aware(candle["open_time"])
            if open_time in existing:
                continue
            self.session.add(m.MarketCandle(
                instrument_id=instrument.id, interval=interval,
                **{**candle, "open_time": open_time},
            ))
            added += 1
        await self.session.flush()
        return added

    async def latest_snapshot(self, symbol: str) -> m.MarketSnapshot | None:
        stmt = (
            select(m.MarketSnapshot)
            .join(m.MarketInstrument)
            .where(m.MarketInstrument.symbol == symbol)
            .order_by(m.MarketSnapshot.ts.desc())
            .limit(1)
        )
        return await self.session.scalar(stmt)


class PortfolioRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def open_positions(self, mode: str = "PAPER") -> Sequence[m.Position]:
        stmt = select(m.Position).where(m.Position.status == "OPEN", m.Position.mode == mode)
        return (await self.session.scalars(stmt)).all()

    async def equity_history(self, *, since: datetime | None = None, limit: int = 1000) -> list[dict[str, Any]]:
        stmt = select(m.PortfolioSnapshot).order_by(m.PortfolioSnapshot.ts.asc()).limit(limit)
        if since:
            stmt = stmt.where(m.PortfolioSnapshot.ts >= since)
        rows = (await self.session.scalars(stmt)).all()
        return [
            {
                "ts": r.ts.isoformat(), "equity": r.total_equity, "cash": r.cash,
                "invested": r.invested, "realized_pnl": r.realized_pnl,
                "unrealized_pnl": r.unrealized_pnl, "drawdown_pct": r.drawdown_pct,
            }
            for r in rows
        ]

    async def trades(self, *, since: datetime | None = None, limit: int = 200) -> Sequence[m.Trade]:
        stmt = select(m.Trade).order_by(m.Trade.created_at.desc()).limit(limit)
        if since:
            stmt = stmt.where(m.Trade.created_at >= since)
        return (await self.session.scalars(stmt)).all()


class StateRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self) -> m.SystemState:
        row = await self.session.get(m.SystemState, 1)
        if row is None:
            row = m.SystemState(id=1)
            self.session.add(row)
            await self.session.flush()
        return row

    async def update(self, **fields: Any) -> m.SystemState:
        row = await self.get()
        for key, value in fields.items():
            setattr(row, key, value)
        await self.session.flush()
        return row


class SettingsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, key: str, default: Any = None) -> Any:
        row = await self.session.get(m.Setting, key)
        if row is None:
            return default
        return row.value.get("value", default)

    async def set(self, key: str, value: Any, *, protected: bool = False) -> m.Setting:
        row = await self.session.get(m.Setting, key)
        if row is None:
            row = m.Setting(key=key, value={"value": value}, protected=protected)
            self.session.add(row)
        else:
            if row.protected:
                from profitra.core.errors import ProfitRaError

                raise ProfitRaError(f"setting '{key}' is protected and cannot be changed at runtime")
            row.value = {"value": value}
        await self.session.flush()
        return row

    async def last_n_days(self, model: type[T], days: int) -> Sequence[T]:
        since = datetime.now(UTC) - timedelta(days=days)
        column = getattr(model, "created_at", None) or model.ts
        stmt = select(model).where(column >= since).order_by(column.desc())
        return (await self.session.scalars(stmt)).all()
