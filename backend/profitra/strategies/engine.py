"""Strategy Engine: aggregates independent strategy signals into proposals."""

from __future__ import annotations

from collections import defaultdict

from profitra.config import TradingMode, get_settings
from profitra.core.events import EventBus
from profitra.db.base import session_scope
from profitra.db.repositories import EventRepository, SettingsRepository
from profitra.market.providers import Candle
from profitra.strategies.base import TradeProposal
from profitra.strategies.registry import StrategyRegistry

STATUS_WEIGHT = {"RESEARCH": 0.25, "BACKTESTED": 0.5, "PAPER": 0.75, "ADMITTED": 1.0, "REJECTED": 0.0}


class StrategyEngine:
    def __init__(self, registry: StrategyRegistry | None = None, bus: EventBus | None = None) -> None:
        self.registry = registry or StrategyRegistry()
        self.bus = bus or EventBus()

    async def propose(
        self,
        symbol: str,
        candles: list[Candle],
        *,
        ai_direction: str | None = None,
        min_consensus: float = 0.45,
    ) -> list[TradeProposal]:
        """Require multi-strategy agreement (or a strong admitted signal + AI agreement)."""
        if not candles:
            return []
        states = await self.registry.states()
        learned_weights: dict[str, float] = {}
        settings = get_settings()
        async with session_scope() as session:
            params = await SettingsRepository(session).get("paper_learning_params_v1", {})
            effective_mode = await SettingsRepository(session).get("runtime_trading_mode")
            promoted = await SettingsRepository(session).get("live_learning_promotion", False)
        paper_mode = (effective_mode or settings.trading_mode.value) == TradingMode.PAPER
        if paper_mode or (promoted and settings.live_trading_enabled):
            learned_weights = dict((params or {}).get("strategy_weights", {}))
        votes: dict[str, float] = defaultdict(float)
        supporters: dict[str, list[str]] = defaultdict(list)
        reasons: dict[str, list[str]] = defaultdict(list)
        total_weight = 0.0

        for strategy in self.registry.all():
            state = states.get(strategy.id, {"status": "RESEARCH", "is_active": True})
            if not state.get("is_active", True):
                continue
            weight = STATUS_WEIGHT.get(state.get("status", "RESEARCH"), 0.25)
            weight *= float(learned_weights.get(strategy.id, 1.0))
            if weight <= 0:
                continue
            total_weight += weight
            signals = strategy.generate_signals(candles)
            latest = signals[-1] if signals else None
            if latest is None or latest.action == "HOLD":
                continue
            votes[latest.action] += weight * latest.strength
            supporters[latest.action].append(strategy.id)
            reasons[latest.action].append(f"{strategy.name}: {latest.reason}")

        proposals: list[TradeProposal] = []
        for side in ("BUY", "SELL"):
            if votes[side] <= 0:
                continue
            consensus = votes[side] / max(total_weight, 1e-9)
            distinct = len(set(supporters[side]))
            strong_single = distinct == 1 and max(
                (s for s in self.registry.all() if s.id in supporters[side]),
                key=lambda s: s.id,
            ) is not None and any(
                states.get(s.id, {}).get("status") == "ADMITTED" for s in self.registry.all()
                if s.id in supporters[side]
            )
            agreement = distinct >= 2 or (strong_single and ai_direction == side)
            if consensus >= min_consensus and agreement:
                proposals.append(TradeProposal(
                    symbol=symbol, side=side, strength=round(min(consensus, 1.0), 4),
                    strategies=tuple(sorted(set(supporters[side]))),
                    reasons=tuple(reasons[side][:5]), consensus=round(consensus, 4),
                ))

        proposals.sort(key=lambda p: p.consensus, reverse=True)
        async with session_scope() as session:
            await EventRepository(session).ai_activity(
                module="StrategyEngine",
                action=f"evaluated {len(self.registry.all())} strategies for {symbol}",
                detail={"proposals": [p.__dict__ for p in proposals], "ai_direction": ai_direction},
            )
        return proposals
