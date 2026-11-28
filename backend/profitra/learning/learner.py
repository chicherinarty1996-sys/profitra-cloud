"""Controlled self-learning from closed PAPER trades.

Deterministic evidence → lessons → conservative PAPER-only gating adjustments.
The learner cannot change Risk Manager limits, cannot enable LIVE and never
claims that past paper results guarantee future outcomes.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from profitra.config import Settings, TradingMode, get_settings
from profitra.core.events import EventBus, EventType
from profitra.core.logging import get_logger
from profitra.core.utils import ensure_aware
from profitra.db.base import session_scope
from profitra.db.models import LearningLesson, Trade
from profitra.db.repositories import EventRepository, SettingsRepository

logger = get_logger(__name__)

PARAMS_KEY = "paper_learning_params_v1"
CYCLE_KEY = "paper_learning_cycle_v1"
MIN_SAMPLE = 30  # small samples are noise, not evidence — never adjust weights on them
LESSON_STALE_CYCLES = 3  # cycles without supporting trades before a lesson expires
LESSON_MAX_AGE_DAYS = 14  # days without supporting trades before a lesson expires
LESSON_EVIDENCE_WINDOW_DAYS = LESSON_MAX_AGE_DAYS  # only recent trades count as evidence
DEFAULT_PARAMS: dict[str, Any] = {
    "min_confidence": 0.30,
    "strategy_weights": {},
    "cooldown_minutes": 0,
    "lessons_count": 0,
    "min_sample": MIN_SAMPLE,
}


def _as_utc(value: Any) -> datetime | None:
    """Parse an ISO timestamp from lesson evidence, tolerating legacy values."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


@dataclass(slots=True)
class LearningReport:
    mode: str
    trades_analysed: int
    lessons: list[dict[str, Any]] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_PARAMS))
    status: str = "INSUFFICIENT_DATA"

    def as_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode, "trades_analysed": self.trades_analysed,
            "lessons": self.lessons, "params": self.params, "status": self.status,
            "live_applies": False,
        }


class PerformanceLearner:
    def __init__(self, settings: Settings | None = None, bus: EventBus | None = None) -> None:
        self.settings = settings or get_settings()
        self.bus = bus or EventBus()

    async def run(self) -> LearningReport:
        report = LearningReport(mode=self.settings.trading_mode.value, trades_analysed=0)
        if self.settings.trading_mode != TradingMode.PAPER:
            report.status = "DISABLED_OUTSIDE_PAPER"
            return report

        cutoff = datetime.now(UTC) - timedelta(days=LESSON_EVIDENCE_WINDOW_DAYS)
        async with session_scope() as session:
            trades = (await session.scalars(
                select(Trade).where(
                    Trade.closed_at.is_not(None), Trade.closed_at >= cutoff
                ).order_by(Trade.closed_at.desc()).limit(300)
            )).all()
        report.trades_analysed = len(trades)
        if len(trades) < MIN_SAMPLE:
            # Without a meaningful sample there is no evidence to justify any
            # PAPER adjustment. Drop stale lessons and reset weights so a few
            # noisy trades can never produce a permanent parameter change.
            async with session_scope() as session:
                await self._expire_all(session, "insufficient_sample")
                await SettingsRepository(session).set(PARAMS_KEY, dict(DEFAULT_PARAMS))
            report.status = "INSUFFICIENT_DATA"
            return report

        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for trade in trades:
            reason = trade.entry_reason or {}
            entry = {
                "trade_id": str(trade.id),
                "closed_at": ensure_aware(trade.closed_at).isoformat(),
                "pnl": float(trade.pnl or 0),
                "strategy": str(reason.get("strategy_id") or "unknown"),
                "confidence": float(reason.get("confidence") or 0.5),
                "spread_pct": float(reason.get("spread_pct") or 0),
                "atr_pct": float(reason.get("atr_pct") or 0),
                "hour": ensure_aware(trade.opened_at).hour,
            }
            groups[("strategy", entry["strategy"])].append(entry)
            groups[("confidence", "low" if entry["confidence"] < 0.5 else "high")].append(entry)
            groups[("spread", "wide" if entry["spread_pct"] > 0.5 else "normal")].append(entry)
            groups[("volatility", "high" if entry["atr_pct"] > 3 else "normal")].append(entry)
            groups[("session", f"hour_{entry['hour'] // 4 * 4:02d}")].append(entry)

        learned: list[dict[str, Any]] = []
        now = datetime.now(UTC)
        async with session_scope() as session:
            repo = SettingsRepository(session)
            cycle = int(await repo.get(CYCLE_KEY, 0) or 0) + 1
            await repo.set(CYCLE_KEY, cycle)
            known = (await session.scalars(select(LearningLesson))).all()
            by_key = {(r.category, r.subject): r for r in known}
            supported: set[tuple[str, str]] = set()

            for (category, subject), items in groups.items():
                if len(items) < MIN_SAMPLE:
                    continue
                wins = sum(1 for i in items if i["pnl"] > 0)
                win_rate = wins / len(items)
                avg_pnl = sum(i["pnl"] for i in items) / len(items)
                if win_rate >= 0.45 or avg_pnl >= 0:
                    continue
                rule = (
                    f"Не открывать сделки с признаком '{subject}' ({category}) без "
                    "повторной проверки: на истории PAPER проигрышных сделок больше 55%."
                )
                previous_evidence = dict((by_key.get((category, subject)).evidence or {})
                                         if by_key.get((category, subject)) else {})
                newest_trade = max(items, key=lambda i: i["closed_at"])
                has_new_support = (
                    previous_evidence.get("last_support_trade_id") != newest_trade["trade_id"]
                )
                evidence = {
                    "sample": len(items), "win_rate": round(win_rate, 3),
                    "avg_pnl": round(avg_pnl, 4),
                    "verified_at": now.isoformat() if has_new_support
                    else previous_evidence.get("verified_at", now.isoformat()),
                    "last_support_cycle": cycle if has_new_support
                    else int(previous_evidence.get("last_support_cycle") or cycle),
                    "last_support_trade_id": newest_trade["trade_id"],
                    "last_support_at": newest_trade["closed_at"],
                }
                row = by_key.get((category, subject))
                if row is None:
                    session.add(LearningLesson(
                        category=category, subject=subject, rule=rule,
                        evidence=evidence, status="ACTIVE",
                    ))
                else:
                    row.evidence = evidence
                    row.rule = rule
                    row.status = "ACTIVE"
                supported.add((category, subject))
                learned.append({
                    "category": category, "subject": subject,
                    "rule": rule, "evidence": evidence,
                })

            # Lessons whose negative pattern is no longer observed must not
            # keep suppressing strategy weights forever.
            for row in known:
                key = (row.category, row.subject)
                if row.status != "ACTIVE" or key in supported:
                    continue
                if self._is_stale(row.evidence, cycle, now):
                    evidence = dict(row.evidence or {})
                    evidence["deactivated_at"] = now.isoformat()
                    evidence["deactivation_reason"] = "stale_evidence"
                    row.evidence = evidence
                    row.status = "EXPIRED"
                else:
                    learned.append({
                        "category": row.category, "subject": row.subject,
                        "rule": row.rule, "evidence": row.evidence,
                    })

            params = await self._derive_params(learned)
            await repo.set(PARAMS_KEY, params)
            rows = (await session.scalars(
                select(LearningLesson).where(LearningLesson.status == "ACTIVE")
                .order_by(LearningLesson.id.desc()).limit(50)
            )).all()
            report.lessons = [{
                "id": r.id, "category": r.category, "subject": r.subject,
                "rule": r.rule, "evidence": r.evidence, "status": r.status,
            } for r in rows]
        report.params = params
        report.status = "ACTIVE" if report.lessons else "NO_NEGATIVE_PATTERN"

        await self._record(report)
        return report

    async def current(self) -> LearningReport:
        async with session_scope() as session:
            params = await SettingsRepository(session).get(PARAMS_KEY, DEFAULT_PARAMS)
            rows = (await session.scalars(
                select(LearningLesson).order_by(LearningLesson.id.desc()).limit(50)
            )).all()
        active = [r for r in rows if r.status == "ACTIVE"]
        return LearningReport(
            mode=self.settings.trading_mode.value,
            trades_analysed=0,
            lessons=[{
                "id": r.id, "category": r.category, "subject": r.subject,
                "rule": r.rule, "evidence": r.evidence, "status": r.status,
            } for r in rows],
            params=params or DEFAULT_PARAMS,
            status="ACTIVE" if active else "INSUFFICIENT_DATA",
        )

    @staticmethod
    def _is_stale(evidence: dict[str, Any] | None, cycle: int, now: datetime) -> bool:
        """A lesson expires when its evidence has not been refreshed recently."""
        evidence = evidence or {}
        last_cycle = int(evidence.get("last_support_cycle") or 0)
        if last_cycle > 0 and cycle - last_cycle >= LESSON_STALE_CYCLES:
            return True
        verified_at = _as_utc(evidence.get("verified_at"))
        if verified_at is None:
            return True  # legacy/unknown evidence cannot justify a persistent rule
        return now - verified_at >= timedelta(days=LESSON_MAX_AGE_DAYS)

    @staticmethod
    async def _expire_all(session: Any, reason: str) -> None:
        now = datetime.now(UTC)
        rows = (await session.scalars(
            select(LearningLesson).where(LearningLesson.status == "ACTIVE")
        )).all()
        for row in rows:
            evidence = dict(row.evidence or {})
            evidence["deactivated_at"] = now.isoformat()
            evidence["deactivation_reason"] = reason
            row.evidence = evidence
            row.status = "EXPIRED"

    @staticmethod
    async def _derive_params(learned: list[dict[str, Any]]) -> dict[str, Any]:
        params: dict[str, Any] = dict(DEFAULT_PARAMS)
        applicable = [
            item for item in learned
            if int((item.get("evidence") or {}).get("sample") or 0) >= MIN_SAMPLE
        ]
        params["lessons_count"] = len(applicable)
        weights: dict[str, float] = {}
        for item in applicable:
            if item["category"] == "strategy":
                weights[item["subject"]] = 0.5  # halve, never remove entirely
            if item["category"] == "confidence" and item["subject"] == "low":
                params["min_confidence"] = max(params["min_confidence"], 0.5)
            if item["category"] == "spread" and item["subject"] == "wide":
                params["max_spread_pct"] = 0.5
        params["strategy_weights"] = weights
        return params

    async def _record(self, report: LearningReport) -> None:
        async with session_scope() as session:
            await EventRepository(session).activity(
                module="PerformanceLearner",
                action=f"analysed {report.trades_analysed} paper trades",
                detail={"status": report.status, "lessons": len(report.lessons)},
            )
        await self.bus.emit(EventType.AUDIT_REPORT, learning=report.as_dict())
