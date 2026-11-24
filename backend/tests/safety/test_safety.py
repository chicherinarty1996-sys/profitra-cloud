"""Emergency stop, LIVE lock and risk-manager bypass prevention."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from profitra.core.errors import LiveTradingNotAllowedError, ProfitRaError, TradingHaltedError
from profitra.core.lifecycle import LifecycleManager
from profitra.core.utils import utcnow
from profitra.db.base import session_scope
from profitra.db.models import PaperOrder
from profitra.db.repositories import StateRepository
from profitra.execution.engine import ExecutionEngine
from profitra.portfolio.manager import PortfolioManager
from profitra.risk.manager import RiskManager
from tests.conftest import intent, make_ticker


async def test_emergency_stop_blocks_new_orders(bus, isolated_database):
    lifecycle = LifecycleManager(isolated_database, bus)
    risk = RiskManager(isolated_database, lifecycle, bus)
    portfolio = PortfolioManager(isolated_database, bus)
    engine = ExecutionEngine(risk, portfolio, bus, isolated_database)
    await lifecycle.start()
    await lifecycle.emergency_stop("test incident")
    result = await engine.submit(intent(), make_ticker())
    assert result.status == "BLOCKED"
    assert "halted" in result.reason.lower()
    async with session_scope() as session:
        count = await session.scalar(select(func.count()).select_from(PaperOrder))
    assert count == 0


async def test_resume_from_emergency_requires_owner_confirmation(bus, isolated_database):
    lifecycle = LifecycleManager(isolated_database, bus)
    await lifecycle.start()
    await lifecycle.emergency_stop("test")
    with pytest.raises(TradingHaltedError):
        await lifecycle.resume()
    with pytest.raises(TradingHaltedError):
        await lifecycle.reset_emergency_stop(owner_confirmed=False)
    await lifecycle.reset_emergency_stop(owner_confirmed=True)
    assert lifecycle.status.value == "PAUSED"
    await lifecycle.resume()
    assert lifecycle.can_trade


async def test_live_requires_owner_approval_and_paper_period(bus, isolated_database):
    lifecycle = LifecycleManager(isolated_database, bus)
    await lifecycle.start()
    eligibility = await lifecycle.live_eligibility()
    assert eligibility["eligible"] is False
    with pytest.raises(LiveTradingNotAllowedError):
        await lifecycle.assert_live_allowed()

    # Approval from a non-owner must be rejected.
    with pytest.raises(TradingHaltedError):
        await lifecycle.approve_live(user_id=999)

    await lifecycle.approve_live(user_id=12345)
    eligibility = await lifecycle.live_eligibility()
    assert eligibility["owner_approval_in_database"] is True
    assert eligibility["eligible"] is False  # 30 paper days not complete

    async with session_scope() as session:
        state = await StateRepository(session).get()
        state.paper_started_at = utcnow() - timedelta(days=31)
    eligibility = await lifecycle.live_eligibility()
    # env flags and environment are still closed — never auto-enabled.
    assert eligibility["eligible"] is False


async def test_mode_button_cannot_enable_live_without_gates(bus, isolated_database):
    lifecycle = LifecycleManager(isolated_database, bus)
    await lifecycle.start()
    assert await lifecycle.effective_mode() == "PAPER"

    result = await lifecycle.request_mode("PAPER", user_id=12345)
    assert result["mode"] == "PAPER"
    assert await lifecycle.effective_mode() == "PAPER"

    with pytest.raises(LiveTradingNotAllowedError):
        await lifecycle.request_mode("LIVE", user_id=12345)
    assert await lifecycle.effective_mode() == "PAPER"

    with pytest.raises(TradingHaltedError):
        await lifecycle.request_mode("PAPER", user_id=999)


async def test_learning_promotion_requires_live_gates(bus, isolated_database):
    lifecycle = LifecycleManager(isolated_database, bus)
    await lifecycle.start()
    with pytest.raises(LiveTradingNotAllowedError):
        await lifecycle.promote_learning(user_id=12345)
    assert await lifecycle.live_learning_enabled() is False


async def test_execution_cannot_bypass_risk_manager(bus, isolated_database, monkeypatch):
    lifecycle = LifecycleManager(isolated_database, bus)
    await lifecycle.start()
    risk = RiskManager(isolated_database, lifecycle, bus)
    portfolio = PortfolioManager(isolated_database, bus)
    engine = ExecutionEngine(risk, portfolio, bus, isolated_database)

    async def always_block(intent, context):
        from profitra.risk.manager import RiskDecision

        return RiskDecision(approved=False, reason="forced block for safety test")

    monkeypatch.setattr(risk, "evaluate", always_block)
    result = await engine.submit(intent(), make_ticker())
    assert result.status == "BLOCKED"
    async with session_scope() as session:
        count = await session.scalar(select(func.count()).select_from(PaperOrder))
    assert count == 0


async def test_degraded_component_blocks_resume(bus, isolated_database):
    lifecycle = LifecycleManager(isolated_database, bus)
    await lifecycle.start()
    await lifecycle.pause("maintenance")
    from profitra.core.lifecycle import HealthReport

    lifecycle.last_health = [HealthReport("database", False, "down", True)]
    with pytest.raises(ProfitRaError):
        await lifecycle.resume()
