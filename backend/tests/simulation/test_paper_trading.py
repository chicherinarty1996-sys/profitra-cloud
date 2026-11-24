"""Paper execution: costs, partial fills, cancellation, idempotency, restart-safe cash."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from profitra.core.errors import DuplicateOrderError
from profitra.core.lifecycle import LifecycleManager
from profitra.db.base import session_scope
from profitra.db.models import PaperOrder, Position, Trade
from profitra.execution.engine import ExecutionEngine
from profitra.execution.paper import PaperConfig, PaperTradingSimulator
from profitra.portfolio.manager import PortfolioManager
from profitra.risk.manager import RiskManager
from tests.conftest import intent, make_ticker


def build_engine(bus, settings, *, paper_config=None):
    lifecycle = LifecycleManager(settings, bus)
    risk = RiskManager(settings, lifecycle, bus)
    portfolio = PortfolioManager(settings, bus)
    paper = PaperTradingSimulator(paper_config, settings)
    engine = ExecutionEngine(risk, portfolio, bus, settings, paper)
    return lifecycle, portfolio, engine


async def test_simulator_applies_slippage_and_fees():
    sim = PaperTradingSimulator(PaperConfig(partial_fill_probability=0, cancel_probability=0))
    ticker = make_ticker(price=100.0)
    fill = sim.simulate(intent(), ticker)
    assert fill.status == "FILLED"
    assert fill.price > ticker.last  # buy pays ask + slippage
    assert fill.fee > 0


async def test_deterministic_partial_and_cancellation():
    deterministic = PaperTradingSimulator(
        PaperConfig(partial_fill_probability=1.0, cancel_probability=0)
    )
    same_intent = intent()
    first = deterministic.simulate(same_intent, make_ticker())
    second = deterministic.simulate(same_intent, make_ticker())
    assert first.status == second.status == "PARTIAL"
    assert first.amount == second.amount
    assert 0 < first.amount < 0.1

    cancelling = PaperTradingSimulator(
        PaperConfig(partial_fill_probability=0, cancel_probability=1.0)
    )
    assert cancelling.simulate(intent(), make_ticker()).status == "CANCELLED"


async def test_execution_submit_open_position_and_duplicate(bus, isolated_database):
    lifecycle, portfolio, engine = build_engine(bus, isolated_database)
    await lifecycle.start()
    order_intent = intent()
    result = await engine.submit(order_intent, make_ticker())
    assert result.status in {"FILLED", "PARTIAL"}, result.reason
    assert result.fill is not None and result.fill.fee > 0

    with pytest.raises(DuplicateOrderError):
        await engine.submit(order_intent, make_ticker())

    async with session_scope() as session:
        assert len((await session.scalars(select(PaperOrder))).all()) == 1
        positions = (await session.scalars(select(Position))).all()
        assert len(positions) == 1
        trades = (await session.scalars(select(Trade))).all()
        assert len(trades) == 1
    state = await portfolio.state({order_intent.symbol: 100.0})
    assert state.cash < isolated_database.initial_capital
    assert state.positions


async def test_close_realizes_pnl_with_fees(bus, isolated_database):
    from profitra.execution.paper import PaperConfig

    lifecycle, portfolio, engine = build_engine(
        bus, isolated_database,
        paper_config=PaperConfig(partial_fill_probability=0.0, cancel_probability=0.0),
    )
    await lifecycle.start()
    result = await engine.submit(intent(stop_price=90), make_ticker(price=100.0))
    assert result.fill is not None
    async with session_scope() as session:
        position = (await session.scalars(select(Position))).all()[0]
    pnl = await portfolio.close_position(
        position.id, exit_price=110.0, fee=0.5, reason="take profit"
    )
    assert pnl > 0
    state = await portfolio.state()
    assert state.realized_pnl == pytest.approx(pnl, abs=1e-5)


async def test_cash_survives_manager_restart(bus, isolated_database):
    lifecycle, portfolio, engine = build_engine(bus, isolated_database)
    await lifecycle.start()
    await engine.submit(intent(), make_ticker())
    before = await portfolio.cash()
    _, restarted_portfolio, _ = build_engine(bus, isolated_database)
    assert await restarted_portfolio.cash() == pytest.approx(before)
