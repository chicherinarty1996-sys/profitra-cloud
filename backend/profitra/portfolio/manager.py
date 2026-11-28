"""Portfolio Manager: cash, positions, costs, realised/unrealised PnL and drawdown."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from profitra.config import Settings, get_settings
from profitra.core.events import EventBus, EventType
from profitra.core.logging import get_logger
from profitra.core.utils import ensure_aware, utcnow
from profitra.db.base import session_scope
from profitra.db.models import MarketSnapshot, PortfolioSnapshot, Position, Trade
from profitra.db.repositories import EventRepository, PortfolioRepository, SettingsRepository
from profitra.execution.models import Fill, OrderIntent
from profitra.market.providers import Ticker
from profitra.risk.manager import RiskContext

logger = get_logger(__name__)


@dataclass(slots=True)
class PortfolioState:
    cash: float
    positions_value: float
    total_equity: float
    unrealized_pnl: float
    realized_pnl: float
    drawdown_pct: float
    peak_equity: float
    currency: str
    positions: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "cash": round(self.cash, 4), "positions_value": round(self.positions_value, 4),
            "total_equity": round(self.total_equity, 4),
            "unrealized_pnl": round(self.unrealized_pnl, 4),
            "realized_pnl": round(self.realized_pnl, 4),
            "drawdown_pct": round(self.drawdown_pct, 4),
            "peak_equity": round(self.peak_equity, 4),
            "currency": self.currency, "positions": self.positions,
        }


class PortfolioManager:
    CASH_KEY = "portfolio_cash_v1"

    def __init__(self, settings: Settings | None = None, bus: EventBus | None = None) -> None:
        self.settings = settings or get_settings()
        self.bus = bus or EventBus()

    async def cash(self, session: Any | None = None) -> float:
        async def read(db: Any) -> float:
            value = await SettingsRepository(db).get(self.CASH_KEY)
            return float(value) if value is not None else float(self.settings.initial_capital)
        if session is not None:
            return await read(session)
        async with session_scope() as db:
            return await read(db)

    async def _set_cash(self, value: float, *, session: Any | None = None) -> None:
        if session is not None:
            await SettingsRepository(session).set(self.CASH_KEY, round(value, 6))
            return
        async with session_scope() as db:
            await SettingsRepository(db).set(self.CASH_KEY, round(value, 6))

    async def state(
        self, prices: dict[str, float] | None = None, *, mode: str | None = None
    ) -> PortfolioState:
        prices = prices or {}
        cash = await self.cash()
        async with session_scope() as session:
            position_q = select(Position).where(Position.status == "OPEN")
            trade_q = select(Trade).where(Trade.closed_at.is_not(None))
            if mode:
                position_q = position_q.where(Position.mode == mode)
                trade_q = trade_q.where(Trade.mode == mode)
            positions = (await session.scalars(position_q)).all()
            trades = (await session.scalars(trade_q)).all()
            peak_row = await session.scalar(
                select(PortfolioSnapshot.total_equity).order_by(PortfolioSnapshot.total_equity.desc()).limit(1)
            )
        position_dicts: list[dict[str, Any]] = []
        positions_value = 0.0
        unrealized = 0.0
        for p in positions:
            mark = float(prices.get(p.instrument, p.entry_price))
            value = mark * p.amount
            positions_value += value
            unrealized += (mark - p.entry_price) * p.amount - p.entry_fee
            position_dicts.append({
                "id": p.id, "symbol": p.instrument, "amount": p.amount,
                "entry_price": p.entry_price, "mark": mark, "value": value,
                "unrealized_pnl": round((mark - p.entry_price) * p.amount - p.entry_fee, 6),
                "opened_at": p.opened_at.isoformat(),
                "mode": p.mode, "meta": p.meta,
            })
        realized = sum(t.pnl for t in trades)
        peak = max(float(peak_row) if peak_row else 0.0, cash + positions_value,
                   self.settings.initial_capital)
        equity = cash + positions_value
        drawdown = max(0.0, (peak - equity) / peak * 100) if peak > 0 else 0.0
        return PortfolioState(
            cash=cash, positions_value=positions_value, total_equity=equity,
            unrealized_pnl=unrealized, realized_pnl=realized,
            drawdown_pct=drawdown, peak_equity=peak,
            currency=self.settings.quote_currency, positions=position_dicts,
        )

    async def risk_context(
        self,
        *,
        ticker: Ticker | None = None,
        min_order_size: float = 0.0,
        min_order_amount: float = 0.0,
        fee_pct: float = 0.26,
        duplicate: bool = False,
        prices: dict[str, float] | None = None,
        mode: str | None = None,
    ) -> RiskContext:
        state = await self.state(prices, mode=mode)
        since = datetime.now(UTC) - timedelta(days=1)
        async with session_scope() as session:
            trades = (await session.scalars(
                select(Trade).where(Trade.closed_at >= since)
            )).all()
        return RiskContext(
            equity=state.total_equity, cash=state.cash, peak_equity=state.peak_equity,
            daily_realized_pnl=sum(t.pnl for t in trades),
            positions=state.positions, ticker=ticker, min_order_size=min_order_size,
            min_order_amount=min_order_amount, fee_pct=fee_pct, duplicate=duplicate,
        )

    async def open_position(self, intent: OrderIntent, fill: Fill) -> Position:
        notional = fill.amount * fill.price
        position_id = uuid4().hex
        async with session_scope() as session:
            cash = await self.cash(session)
            if cash < notional + fill.fee:
                raise ValueError("insufficient cash to open position")
            await self._set_cash(cash - notional - fill.fee, session=session)
            position = Position(
                id=position_id, instrument=intent.symbol, mode=intent.mode, side="BUY",
                amount=fill.amount, entry_price=fill.price, entry_fee=fill.fee,
                opened_at=fill.ts, status="OPEN",
                meta={"strategy_id": intent.strategy_id, "rationale": intent.rationale,
                      "intent_id": intent.id, **intent.meta},
            )
            session.add(position)
            trade = Trade(
                id=position_id, mode=intent.mode, instrument=intent.symbol, side="BUY",
                amount=fill.amount, entry_price=fill.price, entry_fee=fill.fee,
                pnl=0.0, pnl_pct=0.0, opened_at=fill.ts,
                entry_reason={
                    "strategy_id": intent.strategy_id,
                    "rationale": intent.rationale,
                    **intent.meta,
                },
            )
            session.add(trade)
            await EventRepository(session).activity(
                module="PortfolioManager", action=f"opened {intent.symbol}",
                detail={"amount": fill.amount, "price": fill.price, "fee": fill.fee},
            )
        await self.bus.emit(EventType.POSITION_OPENED, symbol=intent.symbol,
                            amount=fill.amount, price=fill.price, fee=fill.fee)
        logger.info("position opened", extra={"symbol": intent.symbol, "amount": fill.amount})
        return position

    async def close_position(
        self, position_id: str, *, exit_price: float, fee: float, reason: str = ""
    ) -> float:
        async with session_scope() as session:
            position = await session.get(Position, position_id)
            if position is None or position.status != "OPEN":
                raise ValueError(f"position {position_id} is not open")
            trade = await session.get(Trade, position_id)
            proceeds = position.amount * exit_price - fee
            pnl = proceeds - (position.amount * position.entry_price + position.entry_fee)
            notional_in = position.amount * position.entry_price
            pnl_pct = pnl / notional_in * 100 if notional_in > 0 else 0.0
            position.status = "CLOSED"
            if trade is not None:
                trade.exit_price = exit_price
                trade.exit_fee = fee
                trade.pnl = round(pnl, 6)
                trade.pnl_pct = round(pnl_pct, 4)
                trade.closed_at = utcnow()
                trade.exit_reason = {"reason": reason}
            symbol = position.instrument
            await self._set_cash(await self.cash(session) + proceeds, session=session)
            await EventRepository(session).activity(
                module="PortfolioManager", action=f"closed {symbol}",
                detail={"pnl": round(pnl, 6), "reason": reason},
            )
        await self.bus.emit(EventType.POSITION_CLOSED, symbol=symbol, pnl=pnl, reason=reason)
        return pnl

    async def sell_partial(
        self, position_id: str, *, amount: float, exit_price: float,
        fee: float, reason: str = "manual sell",
    ) -> float:
        """Sell part of an open position and realise PnL only for the sold part."""
        if amount <= 0 or exit_price <= 0:
            raise ValueError("invalid sell parameters")
        full_close = False
        async with session_scope() as session:
            position = await session.get(Position, position_id)
            if position is None or position.status != "OPEN":
                raise ValueError(f"position {position_id} is not open")
            old_amount = float(position.amount)
            if amount > old_amount + 1e-9:
                raise ValueError("sell amount exceeds position")
            if amount >= old_amount - max(1e-9, old_amount * 1e-6):
                full_close = True
            else:
                entry_price = float(position.entry_price)
                entry_fee_part = float(position.entry_fee) * (amount / old_amount)
                proceeds = amount * exit_price - fee
                cost = amount * entry_price + entry_fee_part
                pnl = proceeds - cost
                pnl_pct = (pnl / (amount * entry_price) * 100) if amount * entry_price else 0.0
                position.amount = old_amount - amount
                position.entry_fee = float(position.entry_fee) - entry_fee_part
                symbol = position.instrument
                trade = await session.get(Trade, position_id)
                if trade is not None:
                    trade.amount = max(float(trade.amount) - amount, 0.0)
                session.add(Trade(
                    id=uuid4().hex, mode=position.mode, instrument=symbol, side="SELL",
                    amount=amount, entry_price=entry_price, entry_fee=entry_fee_part,
                    exit_price=exit_price, exit_fee=fee,
                    pnl=round(pnl, 6), pnl_pct=round(pnl_pct, 4),
                    opened_at=position.opened_at, closed_at=utcnow(),
                    exit_reason={"reason": reason},
                ))
                await self._set_cash(await self.cash(session) + proceeds, session=session)
        if full_close:
            return await self.close_position(
                position_id, exit_price=exit_price, fee=fee, reason=reason
            )
        await self.bus.emit(EventType.POSITION_CLOSED, symbol=symbol, pnl=pnl, reason=reason)
        return pnl

    async def snapshot(
        self, prices: dict[str, float] | None = None, *, mode: str | None = None
    ) -> PortfolioState:
        state = await self.state(prices, mode=mode)
        async with session_scope() as session:
            session.add(PortfolioSnapshot(
                ts=utcnow(), mode=self.settings.trading_mode.value,
                total_equity=state.total_equity, cash=state.cash,
                invested=state.positions_value, realized_pnl=state.realized_pnl,
                unrealized_pnl=state.unrealized_pnl, drawdown_pct=state.drawdown_pct,
                payload={"positions": len(state.positions)},
            ))
        return state

    async def latest_prices(self) -> dict[str, float]:
        async with session_scope() as session:
            from sqlalchemy import func as sa_func
            sub = select(MarketSnapshot.instrument_id, sa_func.max(MarketSnapshot.ts).label("mx")).group_by(
                MarketSnapshot.instrument_id).subquery()
            rows = (await session.execute(
                select(MarketSnapshot).join(
                    sub, (MarketSnapshot.instrument_id == sub.c.instrument_id)
                    & (MarketSnapshot.ts == sub.c.mx)
                )
            )).scalars().all()
            from profitra.db.models import MarketInstrument
            symbols = (await session.scalars(select(MarketInstrument))).all()
            id_to_symbol = {i.id: i.symbol for i in symbols}
        cutoff = datetime.now(UTC) - timedelta(minutes=30)
        return {
            id_to_symbol.get(r.instrument_id, ""): r.last
            for r in rows
            if r.instrument_id in id_to_symbol
            and getattr(r, "ts", None) is not None
            and ensure_aware(r.ts) >= cutoff
        }

    async def history(self, *, limit: int = 200) -> list[dict[str, Any]]:
        async with session_scope() as session:
            return await PortfolioRepository(session).equity_history(limit=limit)

    async def trades(self, *, limit: int = 200) -> list[dict[str, Any]]:
        async with session_scope() as session:
            rows = await PortfolioRepository(session).trades(limit=limit)
        return [{
            "id": t.id, "symbol": t.instrument, "side": t.side, "amount": t.amount,
            "entry_price": t.entry_price, "exit_price": t.exit_price,
            "pnl": t.pnl, "pnl_pct": t.pnl_pct,
            "entry_fee": t.entry_fee, "exit_fee": t.exit_fee,
            "opened_at": t.opened_at.isoformat(),
            "closed_at": t.closed_at.isoformat() if t.closed_at else None,
            "entry_reason": t.entry_reason, "exit_reason": t.exit_reason,
        } for t in rows]
