"""Independent Risk Manager. Every order must pass here; nothing can bypass it."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from profitra.config import Settings, get_settings
from profitra.core.errors import ProfitRaError
from profitra.core.events import EventBus, EventType
from profitra.core.lifecycle import LifecycleManager
from profitra.core.logging import get_logger
from profitra.core.utils import utcnow
from profitra.db.base import session_scope
from profitra.db.repositories import EventRepository
from profitra.execution.models import OrderIntent
from profitra.market.providers import Ticker
from profitra.risk.limits import RiskLimits

logger = get_logger(__name__)


@dataclass(slots=True)
class RiskContext:
    equity: float
    cash: float
    peak_equity: float
    daily_realized_pnl: float
    positions: list[dict[str, Any]] = field(default_factory=list)
    ticker: Ticker | None = None
    min_order_size: float = 0.0
    min_order_amount: float = 0.0
    fee_pct: float = 0.26
    duplicate: bool = False
    now: datetime = field(default_factory=utcnow)


@dataclass(slots=True)
class RiskDecision:
    approved: bool
    reason: str
    checks: dict[str, bool] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)
    limits: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "approved": self.approved, "reason": self.reason,
            "checks": self.checks, "details": self.details, "limits": self.limits,
        }


class RiskManager:
    """Deliberately has no reference to AI, Strategy Engine or Telegram."""

    def __init__(
        self,
        settings: Settings | None = None,
        lifecycle: LifecycleManager | None = None,
        bus: EventBus | None = None,
        limits: RiskLimits | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.lifecycle = lifecycle or LifecycleManager(self.settings, bus)
        self.bus = bus or self.lifecycle.bus
        self.limits = limits or RiskLimits.from_settings(self.settings)

    async def evaluate(self, intent: OrderIntent, context: RiskContext) -> RiskDecision:
        checks: dict[str, bool] = {}
        details: dict[str, Any] = {}
        failure = ""

        def require(name: str, ok: bool, reason: str) -> bool:
            nonlocal failure
            checks[name] = bool(ok)
            if not ok and not failure:
                failure = reason
            return bool(ok)

        notional = intent.amount * intent.reference_price
        fee_rate = context.fee_pct / 100
        spread_pct = context.ticker.spread_pct if context.ticker else 0.2
        cost_pct = fee_rate * 2 + spread_pct / 100 + 0.001  # round-trip fees + spread + slippage
        costs = notional * cost_pct
        details.update({
            "notional": round(notional, 6), "estimated_round_trip_cost": round(costs, 6),
            "cost_pct": round(cost_pct * 100, 4),
        })

        # 1. System state and mode gates (re-read the authoritative DB status:
        # another process may have halted the system since this one started).
        await self.lifecycle.sync_from_db()
        require("system_running", self.lifecycle.can_trade, "trading is halted by lifecycle state")
        runtime_mode = str(await self.lifecycle.effective_mode()).upper()
        require("runtime_mode_match", intent.mode == runtime_mode,
                f"intent mode {intent.mode} does not match active mode {runtime_mode}")
        if intent.mode == "LIVE":
            try:
                await self.lifecycle.assert_live_allowed()
                require("live_approved", True, "")
            except ProfitRaError as exc:
                require("live_approved", False, f"LIVE blocked: {exc.message}")
        else:
            require("paper_mode", intent.mode == "PAPER", "only PAPER orders are permitted")

        # 2. Forbidden instruments / leverage
        meta = intent.meta or {}
        regime = str(meta.get("atr_regime") or self.limits.regime(float(meta.get("atr_pct", 0))))
        details["risk_regime"] = regime
        require("no_leverage", float(meta.get("leverage", 1.0)) == 1.0, "leverage is forbidden")
        require("no_margin", not meta.get("margin", False), "margin is forbidden")
        require("no_futures", not meta.get("futures", False), "futures are forbidden")
        require("no_options", not meta.get("options", False), "options are forbidden")
        held = [
            p for p in context.positions
            if p.get("symbol") == intent.symbol and p.get("mode", intent.mode) == intent.mode
        ]
        held_amount = sum(float(p.get("amount", 0) or 0) for p in held)
        is_closing = bool(meta.get("closing")) and bool(held) and intent.side == "SELL"
        require("close_amount_within_position", not is_closing or intent.amount <= held_amount + 1e-9,
                "close amount exceeds the open position")
        details["is_risk_reducing_close"] = is_closing
        details["held_amount"] = round(held_amount, 8)
        require("no_short_selling", intent.side == "BUY" or is_closing,
                "spot short selling is not permitted")

        # 3. Data freshness
        age = (context.now - context.ticker.ts).total_seconds() if context.ticker else 1e9
        details["quote_age_seconds"] = round(age, 2)
        require("fresh_quote", age <= self.settings.quote_max_age_seconds,
                "quote is missing or stale")

        # 4. Balance and minimum size
        # Closing a position returns cash and reduces exposure: it must not be
        # blocked by the entry-side balance or economic-minimum checks.
        require("sufficient_balance",
                is_closing or notional + costs <= max(context.cash, 0),
                "insufficient available balance")
        require("minimum_order_size", intent.amount >= context.min_order_size,
                f"order below exchange minimum ({context.min_order_size})")
        minimum_notional = max(1.0, context.min_order_amount)
        require("minimum_notional", is_closing or notional >= minimum_notional,
                f"order notional is below the exchange minimum ({minimum_notional})")

        # 5. Per-trade risk (stop-based when provided, conservative proxy otherwise)
        if intent.stop_price > 0:
            risk_amount = abs(intent.reference_price - intent.stop_price) * intent.amount + costs
        else:
            atr_pct = float(meta.get("atr_pct", 2.0))
            risk_amount = notional * atr_pct / 100 + costs
        details["risk_amount"] = round(risk_amount, 6)
        max_risk = self.limits.adaptive_risk_amount(context.equity, regime)
        details["max_risk_amount"] = round(max_risk, 6)
        require("risk_per_trade",
                is_closing or risk_amount <= max_risk,
                "trade risk exceeds the per-trade limit")

        # 6. Daily loss and drawdown
        daily_limit = self.limits.adaptive_daily_loss(context.equity, regime)
        require("daily_loss_limit", context.daily_realized_pnl > -daily_limit,
                "daily loss limit reached; new trades blocked until next period")
        drawdown = (
            (context.peak_equity - context.equity) / context.peak_equity * 100
            if context.peak_equity > 0 else 0.0
        )
        details["current_drawdown_pct"] = round(drawdown, 4)
        max_drawdown = self.limits.adaptive_drawdown(context.peak_equity, regime) / max(context.peak_equity, 1) * 100
        require("max_drawdown", drawdown < max_drawdown,
                "maximum drawdown reached; emergency intervention required")

        # 7. Concentration
        existing_notional = sum(
            p.get("amount", 0) * p.get("entry_price", 0)
            for p in context.positions if p.get("symbol") == intent.symbol
        )
        max_position = self.limits.adaptive_position(context.equity, regime)
        require("position_concentration",
                is_closing or existing_notional + notional <= max_position,
                "position would exceed the maximum capital allocation")

        # 8. Economic feasibility (after all costs)
        reward = (
            abs(intent.take_profit - intent.reference_price) * intent.amount
            if intent.take_profit > 0 else risk_amount * 2
        )
        details["expected_reward"] = round(reward, 6)
        require("economically_viable",
                is_closing or (reward > costs * 2 and cost_pct < 0.01),
                "expected move does not justify fees, spread and slippage")

        # 9. Idempotency
        require("not_duplicate", not context.duplicate, "duplicate order intent")

        approved = all(checks.values())
        decision = RiskDecision(
            approved=approved,
            reason="all risk checks passed" if approved else failure,
            checks=checks, details=details, limits=self.limits.as_dict(),
        )
        await self._record(intent, decision)
        return decision

    async def approve_live_owner(self, *, user_id: int) -> dict[str, Any]:
        return await self.lifecycle.approve_live(user_id=user_id)

    async def _record(self, intent: OrderIntent, decision: RiskDecision) -> None:
        async with session_scope() as session:
            await EventRepository(session).risk_event(
                event_type="ORDER_INTENT_EVALUATED",
                decision="APPROVED" if decision.approved else "BLOCKED",
                reason=decision.reason, order_intent_id=intent.id,
                details={"checks": decision.checks, "details": decision.details},
            )
            if not decision.approved:
                await EventRepository(session).activity(
                    module="RiskManager", action=f"blocked {intent.side} {intent.symbol}",
                    status="BLOCKED", detail={"reason": decision.reason},
                )
        if not decision.approved:
            await self.bus.emit(
                EventType.TRADE_BLOCKED,
                intent=intent.as_dict(), reason=decision.reason, checks=decision.checks,
            )
            if "daily loss limit" in decision.reason or "drawdown" in decision.reason:
                await self.bus.emit(EventType.LIMIT_REACHED, reason=decision.reason)
        logger.info("risk decision", extra={
            "intent": intent.id, "approved": decision.approved, "reason": decision.reason,
        })
