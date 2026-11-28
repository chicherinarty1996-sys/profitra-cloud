"""Execution Engine: idempotent, risk-gated order routing.

Never generates ideas. Submits only intents that Risk Manager approved. An
unknown LIVE outcome is reconciled against the exchange before any retry.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select

from profitra.config import Settings, get_settings
from profitra.core.errors import DuplicateOrderError, ProfitRaError
from profitra.core.events import EventBus, EventType
from profitra.core.logging import get_logger
from profitra.db.base import session_scope
from profitra.db.models import LiveOrder, PaperOrder, Position
from profitra.execution.models import ExecutionResult, Fill, OrderIntent
from profitra.execution.paper import PaperTradingSimulator
from profitra.market.providers import Ticker
from profitra.portfolio.manager import PortfolioManager
from profitra.risk.manager import RiskManager

logger = get_logger(__name__)


class ExecutionEngine:
    def __init__(
        self,
        risk_manager: RiskManager,
        portfolio: PortfolioManager,
        bus: EventBus | None = None,
        settings: Settings | None = None,
        paper: PaperTradingSimulator | None = None,
        exchange: Any | None = None,
    ) -> None:
        self.risk = risk_manager
        self.portfolio = portfolio
        self.settings = settings or get_settings()
        self.bus = bus or risk_manager.bus
        self.paper = paper or PaperTradingSimulator(settings=self.settings)
        self.exchange = exchange

    async def submit(
        self,
        intent: OrderIntent,
        ticker: Ticker,
        *,
        min_order_size: float = 0.0,
        fee_pct: float = 0.26,
        min_order_amount: float = 0.0,
        prices: dict[str, float] | None = None,
    ) -> ExecutionResult:
        duplicate = await self._is_duplicate(intent)
        if duplicate:
            raise DuplicateOrderError("order intent was already submitted")

        context = await self.portfolio.risk_context(
            ticker=ticker, min_order_size=min_order_size, fee_pct=fee_pct,
            min_order_amount=min_order_amount,
            duplicate=False, prices=prices, mode=intent.mode,
        )
        decision = await self.risk.evaluate(intent, context)
        if not decision.approved:
            return ExecutionResult(intent=intent, status="BLOCKED", reason=decision.reason)

        if intent.mode == "PAPER":
            return await self._submit_paper(intent, ticker, min_order_size)
        return await self._submit_live(intent, ticker)

    async def close(
        self,
        position_id: str,
        ticker: Ticker,
        *,
        reason: str = "strategy exit",
        min_order_size: float = 0.0,
        prices: dict[str, float] | None = None,
    ) -> ExecutionResult:
        async with session_scope() as session:
            position = await session.get(Position, position_id)
            if position is None or position.status != "OPEN":
                raise ProfitRaError("position is not open", details={"position_id": position_id})
            symbol, amount, mode = position.instrument, position.amount, position.mode
        reference = float(ticker.last) if ticker and float(getattr(ticker, "last", 0)) > 0 else float(
            (prices or {}).get(symbol, 0)
        )
        if reference <= 0:
            raise ProfitRaError("no usable quote to close position", details={"position_id": position_id})
        intent = OrderIntent(
            symbol=symbol, side="SELL", amount=amount,
            reference_price=reference, mode=mode, order_type="MARKET",
            rationale=reason, strategy_id="risk_exit",
            id=f"{position_id}:close:{uuid.uuid4().hex[:8]}",
            meta={"closing": True, "position_id": position_id},
        )
        result = await self.submit(intent, ticker, min_order_size=min_order_size, prices=prices)
        if result.status in ("BLOCKED", "REJECTED"):
            # Risk-reducing exits must still respect Risk Manager, but an operator
            # can always use Emergency Stop / manual position management.
            logger.warning("close order not executed", extra={"reason": result.reason})
        return result

    async def reconcile(self) -> list[dict[str, Any]]:
        """Resolve unknown LIVE orders by querying the exchange, never by resending."""
        if self.exchange is None:
            return []
        results: list[dict[str, Any]] = []
        async with session_scope() as session:
            pending = (await session.scalars(
                select(LiveOrder).where(LiveOrder.status.in_(["SENT", "UNKNOWN", "PENDING"]))
            )).all()
            data = [(r.id, r.idempotency_key) for r in pending]
        for order_id, key in data:
            try:
                record = await self.exchange.query_order(idempotency_key=key)
            except Exception as exc:  # noqa: BLE001
                logger.warning("reconciliation failed", extra={"order": order_id, "error": str(exc)[:120]})
                continue
            if record:
                results.append(record)
                async with session_scope() as session:
                    row = await session.get(LiveOrder, order_id)
                    if row is not None:
                        row.status = str(record.get("status", row.status)).upper()
                        row.filled_amount = float(record.get("filled_amount", row.filled_amount))
                        row.avg_fill_price = float(record.get("avg_price", row.avg_fill_price))
        return results

    # ------------------------------------------------------------------ internal
    async def _apply_fill(self, intent: OrderIntent, fill: Fill) -> None:
        """Reflect a fill in the portfolio according to the order side.

        A SELL closes (or reduces) an existing position; it must never create
        a new BUY position or debit cash a second time.
        """
        if intent.side == "BUY":
            await self.portfolio.open_position(intent, fill)
            return
        if intent.side != "SELL":
            raise ProfitRaError("unsupported order side", details={"side": intent.side})
        position_id = str(intent.meta.get("position_id") or "")
        if not position_id:
            raise ProfitRaError("close intent has no position_id",
                                details={"intent_id": intent.id})
        if fill.amount <= 0:
            return
        async with session_scope() as session:
            row = await session.get(Position, position_id)
            if row is None or row.status != "OPEN":
                logger.warning("SELL fill ignored: position is not open", extra={
                    "position_id": position_id, "order": intent.id,
                })
                return
            available = float(row.amount)
        amount = min(fill.amount, available)
        ratio = amount / fill.amount if fill.amount > 0 else 1.0
        await self.portfolio.sell_partial(
            position_id, amount=amount, exit_price=fill.price, fee=fill.fee * ratio,
            reason=intent.rationale or "strategy exit",
        )
        if amount < fill.amount:
            ratio = amount / fill.amount
            async with session_scope() as session:
                row = await session.get(PaperOrder, intent.id)
                if row is not None:
                    row.amount = amount
                    row.filled_amount = amount
                    row.fees = row.fees * ratio
            logger.warning("SELL fill exceeded open amount; sold only the remainder", extra={
                "position_id": position_id, "requested": fill.amount, "sold": amount,
            })

    async def _is_duplicate(self, intent: OrderIntent) -> bool:
        async with session_scope() as session:
            if intent.mode == "PAPER":
                row = await session.scalar(
                    select(PaperOrder).where(PaperOrder.intent_id == intent.id)
                )
            else:
                row = await session.scalar(
                    select(LiveOrder).where(LiveOrder.idempotency_key == intent.idempotency_key)
                )
            return row is not None

    async def _submit_paper(
        self, intent: OrderIntent, ticker: Ticker, min_order_size: float
    ) -> ExecutionResult:
        fill = self.paper.simulate(intent, ticker, min_order_size=min_order_size)
        async with session_scope() as session:
            session.add(PaperOrder(
                id=intent.id, intent_id=intent.id, instrument=intent.symbol,
                side=intent.side, order_type=intent.order_type, amount=intent.amount,
                price=intent.reference_price, status=fill.status,
                filled_amount=fill.amount, avg_fill_price=fill.price, fees=fill.fee,
                reason={"rationale": intent.rationale, "strategy_id": intent.strategy_id},
            ))
        await self.bus.emit(EventType.ORDER_SUBMITTED, intent=intent.as_dict(), mode="PAPER")
        if fill.status in ("FILLED", "PARTIAL"):
            await self._apply_fill(intent, fill)
            return ExecutionResult(intent=intent, fill=fill, status=fill.status, reason=fill.detail)
        return ExecutionResult(intent=intent, fill=fill, status=fill.status, reason=fill.detail)

    async def _submit_live(self, intent: OrderIntent, ticker: Ticker) -> ExecutionResult:
        try:
            await self.risk.lifecycle.assert_live_allowed()
        except ProfitRaError as exc:
            return ExecutionResult(intent=intent, status="BLOCKED", reason=exc.message)

        async with session_scope() as session:
            session.add(LiveOrder(
                id=intent.id, intent_id=intent.id,
                idempotency_key=intent.idempotency_key,
                exchange=intent.exchange, instrument=intent.symbol,
                side=intent.side, amount=intent.amount, price=intent.reference_price,
                status="PENDING",
            ))
        if self.exchange is None:
            async with session_scope() as session:
                row = await session.get(LiveOrder, intent.id)
                if row:
                    row.status = "REJECTED"
                    row.last_error = "LIVE exchange adapter is not configured"
            return ExecutionResult(intent=intent, status="REJECTED",
                                   reason="LIVE exchange adapter is not configured")

        if not getattr(self.exchange, "enabled", True):
            async with session_scope() as session:
                row = await session.get(LiveOrder, intent.id)
                if row:
                    row.status = "REJECTED"
                    row.last_error = "LIVE adapter disabled (missing credentials)"
            return ExecutionResult(intent=intent, status="REJECTED",
                                   reason="LIVE adapter disabled (missing credentials)")

        try:
            record = await self.exchange.place_order(
                symbol=intent.symbol, side=intent.side, amount=intent.amount,
                reference_price=intent.reference_price, idempotency_key=intent.idempotency_key,
            )
        except Exception as exc:  # noqa: BLE001 - never blind-retry a LIVE order
            async with session_scope() as session:
                row = await session.get(LiveOrder, intent.id)
                if row:
                    row.status = "UNKNOWN"
                    row.last_error = str(exc)[:200]
            logger.error("LIVE order outcome unknown; requires reconciliation",
                         extra={"order": intent.id})
            return ExecutionResult(intent=intent, status="UNKNOWN",
                                   reason="outcome unknown; reconciliation required")

        status = str(record.get("status", "SENT")).upper()
        async with session_scope() as session:
            row = await session.get(LiveOrder, intent.id)
            if row:
                row.status = status
                row.exchange_order_id = record.get("exchange_order_id")
        await self.bus.emit(EventType.ORDER_SUBMITTED, intent=intent.as_dict(), mode="LIVE")
        fill = Fill(
            order_id=intent.id, amount=float(record.get("filled_amount", 0) or 0),
            price=float(record.get("avg_price", 0) or 0), fee=0.0,
            status="FILLED" if status == "FILLED" else "PENDING",
            exchange_order_id=record.get("exchange_order_id"),
        )
        if status == "FILLED" and fill.amount > 0:
            await self._apply_fill(intent, fill)
        return ExecutionResult(intent=intent, fill=fill, status=status, reconciled=False)
