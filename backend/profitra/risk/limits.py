"""Risk limits. Immutable at runtime and never modifiable by AI, API or Telegram."""

from __future__ import annotations

from dataclasses import dataclass

from profitra.config import Settings, get_settings


@dataclass(frozen=True, slots=True)
class RiskLimits:
    risk_per_trade_pct: float
    daily_loss_pct: float
    max_drawdown_pct: float
    max_position_pct: float
    min_paper_days_before_live: int
    max_leverage: float = 1.0
    allow_margin: bool = False
    allow_futures: bool = False
    allow_options: bool = False
    allow_short: bool = False

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> RiskLimits:
        s = settings or get_settings()
        return cls(
            risk_per_trade_pct=s.risk_per_trade_pct,
            daily_loss_pct=s.risk_daily_loss_pct,
            max_drawdown_pct=s.risk_max_drawdown_pct,
            max_position_pct=s.risk_max_position_pct,
            min_paper_days_before_live=s.min_paper_days_before_live,
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "risk_per_trade_pct": self.risk_per_trade_pct,
            "daily_loss_pct": self.daily_loss_pct,
            "max_drawdown_pct": self.max_drawdown_pct,
            "max_position_pct": self.max_position_pct,
            "min_paper_days_before_live": self.min_paper_days_before_live,
            "max_leverage": self.max_leverage,
            "allow_margin": self.allow_margin,
            "allow_futures": self.allow_futures,
            "allow_options": self.allow_options,
            "allow_short": self.allow_short,
            "mutable_at_runtime": False,
        }

    def max_risk_amount(self, equity: float) -> float:
        return equity * self.risk_per_trade_pct / 100

    def daily_loss_amount(self, equity: float) -> float:
        return equity * self.daily_loss_pct / 100

    def max_drawdown_amount(self, peak_equity: float) -> float:
        return peak_equity * self.max_drawdown_pct / 100

    def max_position_amount(self, equity: float) -> float:
        return equity * self.max_position_pct / 100
