"""Lifecycle Manager: component health, state transitions, safe trading gates."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any, Protocol

from profitra.config import Settings, TradingMode, get_settings
from profitra.core.errors import LiveTradingNotAllowedError, TradingHaltedError
from profitra.core.events import EventBus, EventType
from profitra.core.logging import get_logger
from profitra.core.utils import ensure_aware, utcnow
from profitra.db.base import session_scope
from profitra.db.repositories import EventRepository, SettingsRepository, StateRepository

logger = get_logger(__name__)


class SystemStatus(StrEnum):
    INITIALIZING = "INITIALIZING"
    RUNNING = "RUNNING"
    DEGRADED = "DEGRADED"
    PAUSED = "PAUSED"
    STOPPED = "STOPPED"
    EMERGENCY_STOPPED = "EMERGENCY_STOPPED"


@dataclass(frozen=True, slots=True)
class HealthReport:
    name: str
    healthy: bool
    detail: str = ""
    critical: bool = True


class HealthCheck(Protocol):
    name: str
    critical: bool

    def __call__(self) -> Awaitable[HealthReport]: ...


@dataclass(slots=True)
class _Component:
    name: str
    check: Callable[[], Awaitable[HealthReport]]
    critical: bool


class LifecycleManager:
    """Owns the single authoritative system state (also persisted in DB)."""

    def __init__(self, settings: Settings | None = None, bus: EventBus | None = None) -> None:
        self.settings = settings or get_settings()
        self.bus = bus or EventBus()
        self.status = SystemStatus.INITIALIZING
        self.pause_reason: str | None = None
        self.emergency_reason: str | None = None
        self.components: dict[str, _Component] = {}
        self.last_health: list[HealthReport] = []
        self._lock = asyncio.Lock()

    def register(self, name: str, check: Callable[[], Awaitable[HealthReport]], *, critical: bool = True) -> None:
        self.components[name] = _Component(name=name, check=check, critical=critical)

    async def start(self) -> None:
        """Start, without ever reviving a persisted halt.

        Cloud workers build a fresh manager and call initialize() every cycle;
        the database, not a fresh in-memory default, is authoritative for a
        halted system. Only the owner-gated resume/reset paths may clear it.
        """
        async with self._lock:
            async with session_scope() as session:
                state = await StateRepository(session).get()
                try:
                    persisted = SystemStatus(state.status)
                except ValueError:
                    persisted = SystemStatus.INITIALIZING
                halted = persisted in (
                    SystemStatus.EMERGENCY_STOPPED, SystemStatus.PAUSED, SystemStatus.STOPPED
                )
                self.pause_reason = state.pause_reason
                self.emergency_reason = state.emergency_reason
                if state.paper_started_at is None:
                    state.paper_started_at = utcnow()
                state.trading_mode = self.settings.trading_mode.value
            if halted:
                self.status = persisted
                logger.info("restored persisted lifecycle state", extra={
                    "status": self.status.value,
                    "pause_reason": self.pause_reason,
                    "emergency_reason": self.emergency_reason,
                })
            else:
                await self._transition(SystemStatus.RUNNING, reason="system started")
            await self.bus.emit(EventType.SYSTEM_STARTED, status=self.status.value)

    async def sync_from_db(self) -> SystemStatus:
        """Refresh in-memory status from the authoritative database row.

        Long-lived API/worker processes share the database with one-shot cloud
        runners. A halt written by another process must be visible before the
        next order, without waiting for a process restart.
        """
        async with session_scope() as session:
            state = await StateRepository(session).get()
        try:
            persisted = SystemStatus(state.status)
        except ValueError:
            persisted = SystemStatus.INITIALIZING
        if persisted != self.status:
            logger.info("lifecycle status synced from database", extra={
                "old": self.status.value, "new": persisted.value,
            })
            self.status = persisted
            self.pause_reason = state.pause_reason
            self.emergency_reason = state.emergency_reason
        return self.status

    async def health_check(self) -> list[HealthReport]:
        reports: list[HealthReport] = []
        for component in self.components.values():
            try:
                report = await asyncio.wait_for(component.check(), timeout=10)
            except TimeoutError:
                report = HealthReport(component.name, False, "health check timed out", component.critical)
            except Exception as exc:  # noqa: BLE001 - a failing check must degrade the system
                report = HealthReport(component.name, False, str(exc)[:200], component.critical)
            reports.append(report)
        self.last_health = reports
        failed_critical = [r for r in reports if not r.healthy and r.critical]
        if failed_critical and self.status in (SystemStatus.RUNNING, SystemStatus.DEGRADED):
            logger.error("critical component unhealthy", extra={
                "components": [r.name for r in failed_critical],
            })
            await self._transition(SystemStatus.DEGRADED, reason="critical component failure")
            await self.bus.emit(
                EventType.COMPONENT_DEGRADED,
                components=[r.name for r in failed_critical],
            )
        elif not failed_critical and self.status == SystemStatus.DEGRADED:
            await self._transition(SystemStatus.RUNNING, reason="components recovered")
        async with session_scope() as session:
            state = await StateRepository(session).get()
            state.last_health_check_at = utcnow()
        return reports

    async def pause(self, reason: str = "operator request") -> None:
        async with self._lock:
            if self.status == SystemStatus.EMERGENCY_STOPPED:
                raise TradingHaltedError("emergency stop requires manual reset by the owner")
            await self._transition(SystemStatus.PAUSED, reason=reason, pause_reason=reason)
            await self.bus.emit(EventType.SYSTEM_PAUSED, reason=reason)

    async def resume(self) -> None:
        async with self._lock:
            if self.status == SystemStatus.EMERGENCY_STOPPED or self.emergency_reason:
                raise TradingHaltedError("emergency stop requires manual reset by the owner")
            unhealthy = [r.name for r in self.last_health if not r.healthy and r.critical]
            if unhealthy:
                raise TradingHaltedError(f"cannot resume: unhealthy components: {', '.join(unhealthy)}")
            await self._transition(SystemStatus.RUNNING, reason="resumed", pause_reason=None)
            await self.bus.emit(EventType.SYSTEM_RESUMED)

    async def emergency_stop(self, reason: str = "operator request") -> None:
        """Block all new orders. Never force-closes positions automatically."""
        async with self._lock:
            await self._transition(
                SystemStatus.EMERGENCY_STOPPED,
                reason=reason,
                emergency_reason=reason,
            )
            await self.bus.emit(EventType.EMERGENCY_STOP, reason=reason)
        logger.critical("EMERGENCY STOP activated", extra={"reason": reason})

    async def reset_emergency_stop(self, *, owner_confirmed: bool) -> None:
        if not owner_confirmed:
            raise TradingHaltedError("owner confirmation is required to reset an emergency stop")
        async with self._lock:
            await self._transition(
                SystemStatus.PAUSED, reason="emergency stop reset by owner",
                emergency_reason=None, pause_reason="awaiting operator resume",
            )

    async def stop(self, reason: str = "system stop") -> None:
        async with self._lock:
            await self._transition(SystemStatus.STOPPED, reason=reason)
            await self.bus.emit(EventType.SYSTEM_STOPPED, reason=reason)

    @property
    def can_trade(self) -> bool:
        return self.status in (SystemStatus.RUNNING, SystemStatus.DEGRADED)

    def assert_can_trade(self) -> None:
        if not self.can_trade:
            raise TradingHaltedError(f"trading halted: system status is {self.status.value}")

    async def live_eligibility(self) -> dict[str, Any]:
        """Report all independent gates; LIVE stays blocked unless every gate is open."""
        async with session_scope() as session:
            state = await StateRepository(session).get()
        paper_start = state.paper_started_at
        days = 0
        if paper_start is not None:
            days = (utcnow() - ensure_aware(paper_start)).days
        checks = {
            "explicit_env_flag": self.settings.live_trading_enabled,
            "explicit_trading_mode": self.settings.trading_mode == TradingMode.LIVE,
            "explicit_environment": self.settings.environment.value == "live",
            "owner_approval_in_database": state.live_approved_by_user,
            "paper_days_completed": days,
            "paper_period_required": self.settings.min_paper_days_before_live,
            "system_running": self.can_trade,
        }
        checks["eligible"] = all([
            checks["explicit_env_flag"],
            checks["explicit_trading_mode"],
            checks["explicit_environment"],
            checks["owner_approval_in_database"],
            checks["paper_days_completed"] >= checks["paper_period_required"],
            checks["system_running"],
        ])
        return checks

    async def assert_live_allowed(self) -> None:
        eligibility = await self.live_eligibility()
        if not eligibility["eligible"]:
            raise LiveTradingNotAllowedError(
                "LIVE trading is blocked; all required gates must be open",
                details=eligibility,
            )

    async def approve_live(self, *, user_id: int) -> dict[str, Any]:
        """Owner-only action. Does not itself enable LIVE — it only opens one gate."""
        allowed = self.settings.allowed_telegram_user_ids
        if allowed and user_id not in allowed:
            raise TradingHaltedError("user is not in the owner allow-list")
        async with session_scope() as session:
            repo = StateRepository(session)
            state = await repo.get()
            if state.paper_started_at is None:
                await repo.update(paper_started_at=utcnow())
            state = await repo.get()
            state.live_approved_by_user = True
            state.live_approved_at = utcnow()
            await EventRepository(session).audit(
                actor=f"telegram:{user_id}", action="LIVE_APPROVAL_GRANTED",
                target="system_state", after={"live_approved_by_user": True},
            )
        return await self.live_eligibility()

    async def effective_mode(self) -> str:
        """Runtime mode chosen by the owner button; PAPER unless explicitly switched."""
        async with session_scope() as session:
            value = await SettingsRepository(session).get("runtime_trading_mode")
        return str(value) if value in ("PAPER", "LIVE") else self.settings.trading_mode.value

    async def request_mode(self, requested: str, *, user_id: int, api_owner: bool = False) -> dict[str, Any]:
        """Owner-gated mode switch. LIVE requires ALL independent gates to be open."""
        allowed = self.settings.allowed_telegram_user_ids
        if not api_owner and allowed and user_id not in allowed:
            raise TradingHaltedError("user is not in the owner allow-list")
        mode = requested.upper()
        if mode not in ("PAPER", "LIVE"):
            raise ValueError("mode must be PAPER or LIVE")
        if mode == "LIVE":
            eligibility = await self.live_eligibility()
            if not eligibility["eligible"]:
                raise LiveTradingNotAllowedError(
                    "LIVE mode switch blocked; required gates are closed",
                    details=eligibility,
                )
        async with session_scope() as session:
            await SettingsRepository(session).set("runtime_trading_mode", mode)
            await EventRepository(session).audit(
                actor=f"telegram:{user_id}", action="TRADING_MODE_CHANGE",
                target="runtime_trading_mode", after={"mode": mode},
            )
        await self.bus.emit(EventType.SYSTEM_RESUMED if mode == "PAPER" else EventType.LIMIT_REACHED,
                            mode=mode, user_id=user_id)
        return {"mode": mode, "eligibility": await self.live_eligibility()}

    async def live_learning_enabled(self) -> bool:
        async with session_scope() as session:
            value = await SettingsRepository(session).get("live_learning_promotion", False)
        return bool(value)

    async def promote_learning(self, *, user_id: int, api_owner: bool = False) -> dict[str, Any]:
        """Owner-only: allow PAPER-derived lessons to influence LIVE decision weights."""
        allowed = self.settings.allowed_telegram_user_ids
        if not api_owner and allowed and user_id not in allowed:
            raise TradingHaltedError("user is not in the owner allow-list")
        eligibility = await self.live_eligibility()
        if not eligibility["eligible"]:
            raise LiveTradingNotAllowedError(
                "learning cannot be promoted to LIVE while LIVE gates are closed",
                details=eligibility,
            )
        async with session_scope() as session:
            await SettingsRepository(session).set("live_learning_promotion", True)
            await EventRepository(session).audit(
                actor=f"telegram:{user_id}", action="LEARNING_PROMOTED_TO_LIVE",
                target="live_learning_promotion", after={"enabled": True},
            )
        return {"live_learning_promotion": True}

    async def snapshot(self, eligibility: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "trading_mode": await self.effective_mode(),
            "can_trade": self.can_trade,
            "components": [asdict(r) for r in self.last_health],
            "live_eligibility": eligibility,
            "now": utcnow().isoformat(),
        }

    async def _transition(self, new_status: SystemStatus, *, reason: str, **extra: Any) -> None:
        old = self.status
        self.status = new_status
        fields: dict[str, Any] = {"status": new_status.value, "trading_mode": self.settings.trading_mode.value}
        for key in ("pause_reason", "emergency_reason"):
            if key in extra:
                fields[key] = extra[key]
                setattr(self, key, extra[key])
            elif new_status in (SystemStatus.RUNNING, SystemStatus.DEGRADED):
                # A live state must not carry a stale halt reason forward.
                fields[key] = None
                setattr(self, key, None)
        async with session_scope() as session:
            repo = StateRepository(session)
            await repo.update(**fields)
            await EventRepository(session).system_event(
                level="INFO" if new_status != SystemStatus.EMERGENCY_STOPPED else "CRITICAL",
                event="state_transition",
                message=f"{old.value} -> {new_status.value}: {reason}",
                old=old.value, new=new_status.value, reason=reason,
            )
        logger.info("state transition", extra={"old": old.value, "new": new_status.value, "reason": reason})
