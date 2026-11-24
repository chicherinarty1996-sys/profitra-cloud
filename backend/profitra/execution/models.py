"""Order intents and execution results — the only input the Execution Engine accepts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import uuid4

from profitra.core.utils import utcnow


@dataclass(frozen=True, slots=True)
class OrderIntent:
    symbol: str
    side: str  # BUY | SELL
    amount: float
    reference_price: float
    stop_price: float = 0.0
    take_profit: float = 0.0
    order_type: str = "MARKET"
    strategy_id: str = ""
    rationale: str = ""
    mode: str = "PAPER"
    exchange: str = "kraken"
    id: str = field(default_factory=lambda: uuid4().hex)
    idempotency_key: str = ""
    created_at: datetime = field(default_factory=utcnow)
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.idempotency_key:
            object.__setattr__(self, "idempotency_key", f"{self.mode}:{self.symbol}:{self.side}:{self.id}")

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "symbol": self.symbol, "side": self.side, "amount": self.amount,
            "reference_price": self.reference_price, "stop_price": self.stop_price,
            "order_type": self.order_type, "strategy_id": self.strategy_id,
            "rationale": self.rationale, "mode": self.mode,
            "idempotency_key": self.idempotency_key,
            "created_at": self.created_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class Fill:
    order_id: str
    amount: float
    price: float
    fee: float
    status: str = "FILLED"  # FILLED | PARTIAL | CANCELLED | REJECTED | UNKNOWN
    ts: datetime = field(default_factory=utcnow)
    exchange_order_id: str | None = None
    detail: str = ""


@dataclass(slots=True)
class ExecutionResult:
    intent: OrderIntent
    fill: Fill | None = None
    status: str = "PENDING"
    reason: str = ""
    reconciled: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent.as_dict(),
            "fill": {
                "amount": self.fill.amount, "price": self.fill.price, "fee": self.fill.fee,
                "status": self.fill.status, "ts": self.fill.ts.isoformat(),
                "exchange_order_id": self.fill.exchange_order_id,
            } if self.fill else None,
            "status": self.status, "reason": self.reason, "reconciled": self.reconciled,
        }
