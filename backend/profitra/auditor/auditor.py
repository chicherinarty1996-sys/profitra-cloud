"""Independent Performance Auditor. Reports findings; never modifies strategies."""

from __future__ import annotations

from typing import Any

from profitra.backtesting.engine import BacktestResult
from profitra.core.events import EventBus, EventType
from profitra.core.logging import get_logger
from profitra.db.base import session_scope
from profitra.db.models import BacktestResult as BacktestRow
from profitra.db.repositories import EventRepository

logger = get_logger(__name__)


class PerformanceAuditor:
    def __init__(self, bus: EventBus | None = None) -> None:
        self.bus = bus or EventBus()

    async def save_backtest(self, result: BacktestResult) -> int:
        async with session_scope() as session:
            row = BacktestRow(
                strategy_id=result.strategy_id, version=result.version,
                dataset=result.dataset, metrics=result.metrics,
                equity_curve=[round(v, 4) for v in result.equity_curve],
            )
            session.add(row)
            await session.flush()
            return int(row.id)

    async def audit(
        self,
        *,
        strategy_id: str,
        metrics: dict[str, Any],
        paper_days: int = 0,
        risk_events: int = 0,
        benchmark_return_pct: float | None = None,
    ) -> dict[str, Any]:
        checks = {
            "positive_after_costs": float(metrics.get("total_return_pct", 0)) > 0,
            "beats_benchmark": (
                float(metrics.get("excess_return_pct", 0)) > 0
                if benchmark_return_pct is None
                else float(metrics.get("total_return_pct", 0)) > float(benchmark_return_pct)
            ),
            "drawdown_acceptable": float(metrics.get("max_drawdown_pct", 0)) <= 10.0,
            "sample_size_sufficient": int(metrics.get("trade_count", 0)) >= 30,
            "paper_period_completed": paper_days >= 30,
            "no_risk_violations": risk_events == 0,
            "profit_factor_acceptable": float(metrics.get("profit_factor", 0)) > 1.0,
        }
        verdict = "REJECTED" if not checks["positive_after_costs"] or not checks["drawdown_acceptable"] else (
            "ADMITTED_FOR_REVIEW" if all(checks.values()) else "NEEDS_MORE_EVIDENCE"
        )
        warnings = [name for name, ok in checks.items() if not ok]
        report = {
            "strategy_id": strategy_id, "verdict": verdict,
            "checks": checks, "warnings": warnings,
            "metrics": metrics, "paper_days": paper_days,
            "note": "Paper Trading results do not guarantee future live results.",
        }
        async with session_scope() as session:
            await EventRepository(session).ai_activity(
                module="PerformanceAuditor", action=f"audit {strategy_id}",
                detail={"verdict": verdict, "warnings": warnings},
            )
        await self.bus.emit(EventType.AUDIT_REPORT, **report)
        return report

    def detect_degradation(
        self, current: dict[str, Any], previous: dict[str, Any]
    ) -> dict[str, Any]:
        deltas = {
            key: round(float(current.get(key, 0)) - float(previous.get(key, 0)), 4)
            for key in ("total_return_pct", "sharpe", "profit_factor", "win_rate")
        }
        return {
            "deltas": deltas,
            "degraded": deltas["total_return_pct"] < -2 or deltas["sharpe"] < -0.3
            or deltas["profit_factor"] < -0.2,
        }
