"""Volatility-aware position sizing."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SizeResult:
    amount: float
    notional: float
    stop_price: float
    take_profit: float
    risk_amount: float
    reason: str = ""


def atr_position_size(
    *,
    equity: float,
    cash: float,
    risk_amount: float,
    price: float,
    atr: float,
    stop_mult: float,
    target_mult: float,
    max_position: float,
    min_order_size: float = 0.0,
    fee_pct: float = 0.26,
) -> SizeResult:
    """Size = risk budget divided by the ATR-based stop distance."""
    stop_distance = max(abs(float(atr) * stop_mult), price * 0.001)
    if price <= 0 or equity <= 0 or risk_amount <= 0:
        return SizeResult(0, 0, 0, 0, 0, "invalid inputs")
    amount = risk_amount / stop_distance
    notional = amount * price
    max_notional = min(max_position, max(cash * 0.95, 0))
    if notional > max_notional:
        amount = max_notional / price
        notional = amount * price
    if amount * price < 1.0 or amount < min_order_size:
        return SizeResult(0, 0, 0, 0, 0, "below minimum order/notional")
    fee = notional * fee_pct / 100
    return SizeResult(
        amount=round(amount, 8), notional=round(notional, 4),
        stop_price=round(price - stop_distance, 10),
        take_profit=round(price + abs(atr * target_mult), 10),
        risk_amount=round(risk_amount + fee, 4),
    )
