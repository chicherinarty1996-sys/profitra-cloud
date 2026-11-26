"""Owner-configurable, volatility-adaptive risk budget.

AI and API cannot change these at runtime. Hard execution safeguards (no
leverage, fresh quote, balance, idempotency, emergency stop) remain intact.
"""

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
    calm_multiplier: float = 1.5
    normal_multiplier: float = 1.0
    storm_multiplier: float = 0.5
    atr_calm_pct: float = 0.8
    atr_storm_pct: float = 3.0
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
            calm_multiplier=s.risk_calm_multiplier,
            normal_multiplier=s.risk_normal_multiplier,
            storm_multiplier=s.risk_storm_multiplier,
            atr_calm_pct=s.atr_calm_pct,
            atr_storm_pct=s.atr_storm_pct,
        )

    def regime(self, atr_pct: float = 0.0) -> str:
        if atr_pct and atr_pct >= self.atr_storm_pct:
            return "STORM"
        if atr_pct and atr_pct <= self.atr_calm_pct:
            return "CALM"
        return "NORMAL"

    def multiplier(self, regime: str) -> float:
        return {
            "CALM": self.calm_multiplier,
            "NORMAL": self.normal_multiplier,
            "STORM": self.storm_multiplier,
        }.get(regime, self.normal_multiplier)

    def as_dict(self) -> dict[str, object]:
        return {
            "risk_per_trade_pct": self.risk_per_trade_pct,
            "daily_loss_pct": self.daily_loss_pct,
            "max_drawdown_pct": self.max_drawdown_pct,
            "max_position_pct": self.max_position_pct,
            "min_paper_days_before_live": self.min_paper_days_before_live,
            "risk_mode": "adaptive",
            "calm_multiplier": self.calm_multiplier,
            "normal_multiplier": self.normal_multiplier,
            "storm_multiplier": self.storm_multiplier,
            "atr_calm_pct": self.atr_calm_pct,
            "atr_storm_pct": self.atr_storm_pct,
            "max_leverage": self.max_leverage,
            "allow_margin": self.allow_margin,
            "allow_futures": self.allow_futures,
            "allow_options": self.allow_options,
            "allow_short": self.allow_short,
            "mutable_at_runtime": False,
        }

    # Base values (backward compatible)
    def max_risk_amount(self, equity: float) -> float:
        return equity * self.risk_per_trade_pct / 100

    def daily_loss_amount(self, equity: float) -> float:
        return equity * self.daily_loss_pct / 100

    def max_drawdown_amount(self, peak_equity: float) -> float:
        return peak_equity * self.max_drawdown_pct / 100

    def max_position_amount(self, equity: float) -> float:
        return equity * self.max_position_pct / 100

    # Adaptive values
    def adaptive_risk_amount(self, equity: float, regime: str) -> float:
        return self.max_risk_amount(equity) * self.multiplier(regime)

    def adaptive_daily_loss(self, equity: float, regime: str) -> float:
        return self.daily_loss_amount(equity) * self.multiplier(regime)

    def adaptive_drawdown(self, peak_equity: float, regime: str) -> float:
        return self.max_drawdown_amount(peak_equity) * self.multiplier(regime)

    def adaptive_position(self, equity: float, regime: str) -> float:
        return self.max_position_amount(equity) * self.multiplier(regime)
