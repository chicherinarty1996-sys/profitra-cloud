"""Strategy interfaces. Strategies emit signals; they never place orders."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from profitra.market.providers import Candle


@dataclass(frozen=True, slots=True)
class Signal:
    index: int
    ts: datetime
    action: str  # BUY | SELL | HOLD
    strength: float  # 0..1
    reason: str


@dataclass(frozen=True, slots=True)
class TradeProposal:
    symbol: str
    side: str  # BUY | SELL
    strength: float
    strategies: tuple[str, ...]
    reasons: tuple[str, ...] = field(default_factory=tuple)
    consensus: float = 0.0


class Strategy(ABC):
    id: str = "base"
    name: str = "Base"
    family: str = "UNKNOWN"
    version: str = "1.0.0"
    description: str = ""

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        self.params = {**self.default_params(), **(params or {})}

    @classmethod
    def default_params(cls) -> dict[str, Any]:
        return {}

    @abstractmethod
    def generate_signals(self, candles: list[Candle]) -> list[Signal]:
        """Return one signal per candle (HOLD when no action)."""

    def metadata(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "family": self.family,
            "version": self.version, "description": self.description,
            "params": self.params,
        }


def hold_signal(index: int, candle: Candle, reason: str = "") -> Signal:
    return Signal(index=index, ts=candle.open_time, action="HOLD", strength=0.0, reason=reason)


def signal_series(candles: list[Candle], decisions: dict[int, tuple[str, float, str]]) -> list[Signal]:
    return [
        Signal(index=i, ts=c.open_time, action=decisions.get(i, ("HOLD", 0.0, ""))[0],
               strength=decisions.get(i, ("HOLD", 0.0, ""))[1],
               reason=decisions.get(i, ("HOLD", 0.0, ""))[2])
        for i, c in enumerate(candles)
    ]
