"""Realistic paper-trading execution simulator.

Fees, spread, slippage, partial fills, cancellations and minimum order sizes are
modelled. Fill outcomes are deterministic for a given intent ID so tests and
restarts are reproducible.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from profitra.config import Settings, get_settings
from profitra.core.utils import q
from profitra.execution.models import Fill, OrderIntent
from profitra.market.providers import Ticker


@dataclass(frozen=True, slots=True)
class PaperConfig:
    slippage_pct: float = 0.05
    partial_fill_probability: float = 0.15
    cancel_probability: float = 0.02
    fee_pct: float = 0.26


class PaperTradingSimulator:
    def __init__(self, config: PaperConfig | None = None, settings: Settings | None = None) -> None:
        self.config = config or PaperConfig()
        self.settings = settings or get_settings()

    def simulate(self, intent: OrderIntent, ticker: Ticker, *, min_order_size: float = 0.0) -> Fill:
        if intent.amount < min_order_size:
            return Fill(intent.id, 0, 0, 0, "REJECTED", detail="below minimum order size")
        seed = int(hashlib.sha256(intent.idempotency_key.encode()).hexdigest()[:8], 16)
        roll = (seed % 10_000) / 10_000

        if roll < self.config.cancel_probability:
            return Fill(intent.id, 0, 0, 0, "CANCELLED", detail="simulated order cancellation")

        base_price = ticker.ask if intent.side == "BUY" else ticker.bid
        spread = max(ticker.ask - ticker.bid, 0.0)
        slippage = base_price * (self.config.slippage_pct / 100 + spread / base_price / 2)
        fill_price = float(q(base_price + slippage if intent.side == "BUY" else base_price - slippage, 8))

        fill_amount = intent.amount
        status = "FILLED"
        if roll < self.config.cancel_probability + self.config.partial_fill_probability:
            fraction = 0.4 + ((seed >> 8) % 60) / 100  # 0.4 .. 0.99
            fill_amount = float(q(intent.amount * fraction, 8))
            status = "PARTIAL"

        fee = float(q(fill_amount * fill_price * self.config.fee_pct / 100, 8))
        return Fill(intent.id, fill_amount, fill_price, fee, status,
                    detail="paper simulation with costs")
