"""Halts must survive a fresh in-memory manager on every cloud-worker cycle."""

from __future__ import annotations

import pytest

from profitra.core.errors import TradingHaltedError
from profitra.core.lifecycle import LifecycleManager, SystemStatus
from profitra.db.base import session_scope
from profitra.db.repositories import StateRepository


async def _stored() -> tuple[str, str | None, str | None, object]:
    async with session_scope() as session:
        state = await StateRepository(session).get()
        return state.status, state.pause_reason, state.emergency_reason, state.paper_started_at


async def test_emergency_stop_survives_second_start_and_blocks_resume(bus, isolated_database):
    first = LifecycleManager(isolated_database, bus)
    await first.start()
    await first.emergency_stop("verified incident")

    restarted = LifecycleManager(isolated_database, bus)
    await restarted.start()

    assert restarted.status is SystemStatus.EMERGENCY_STOPPED
    assert restarted.can_trade is False
    assert restarted.emergency_reason == "verified incident"
    assert (await _stored())[0] == "EMERGENCY_STOPPED"

    with pytest.raises(TradingHaltedError):
        await restarted.resume()
    assert restarted.status is SystemStatus.EMERGENCY_STOPPED

    # A third fresh manager (the next cloud cycle) is still halted.
    again = LifecycleManager(isolated_database, bus)
    await again.start()
    assert again.status is SystemStatus.EMERGENCY_STOPPED
    with pytest.raises(TradingHaltedError):
        await again.resume()
    with pytest.raises(TradingHaltedError):
        await again.pause("trying to bypass the halt")

    # Only the owner-gated reset can clear it.
    with pytest.raises(TradingHaltedError):
        await again.reset_emergency_stop(owner_confirmed=False)
    await again.reset_emergency_stop(owner_confirmed=True)
    assert again.status is SystemStatus.PAUSED
    await again.resume()
    assert again.status is SystemStatus.RUNNING
    assert (await _stored())[2] is None


async def test_pause_and_stop_survive_restart(bus, isolated_database):
    lifecycle = LifecycleManager(isolated_database, bus)
    await lifecycle.start()
    await lifecycle.pause("scheduled maintenance")

    restarted = LifecycleManager(isolated_database, bus)
    await restarted.start()
    assert restarted.status is SystemStatus.PAUSED
    assert restarted.pause_reason == "scheduled maintenance"
    assert (await _stored())[:2] == ("PAUSED", "scheduled maintenance")
    await restarted.resume()
    assert restarted.can_trade

    await restarted.stop("shutdown")
    third = LifecycleManager(isolated_database, bus)
    await third.start()
    assert third.status is SystemStatus.STOPPED
    assert third.can_trade is False


async def test_fresh_application_initialize_keeps_emergency_stop(isolated_database, bus):
    from profitra.application import ProfitRaApplication

    first = ProfitRaApplication(isolated_database, bus)
    await first.initialize()
    await first.lifecycle.emergency_stop("incident")

    # cloud_sync.run_once() creates a new application and calls initialize().
    second = ProfitRaApplication(isolated_database, bus)
    await second.initialize()
    assert second.lifecycle.status is SystemStatus.EMERGENCY_STOPPED
    assert second.lifecycle.can_trade is False
    with pytest.raises(TradingHaltedError):
        await second.lifecycle.resume()


async def test_start_sets_paper_started_at_even_when_halted(bus, isolated_database):
    async with session_scope() as session:
        await StateRepository(session).update(
            status="EMERGENCY_STOPPED", emergency_reason="legacy halt", paper_started_at=None
        )
    lifecycle = LifecycleManager(isolated_database, bus)
    await lifecycle.start()

    status, _, emergency_reason, paper_started = await _stored()
    assert status == "EMERGENCY_STOPPED"
    assert emergency_reason == "legacy halt"
    assert paper_started is not None
