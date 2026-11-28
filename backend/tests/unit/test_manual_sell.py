"""Owner manual sell and the no-new-entries cooldown."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from profitra.application import ProfitRaApplication
from profitra.core.errors import ProfitRaError
from profitra.core.utils import utcnow
from profitra.db.base import create_tables, init_engine, session_scope
from profitra.db.models import PaperOrder, Position, Trade


async def _app(isolated_database):
    from tests.conftest import fake_aggregator

    app = ProfitRaApplication(isolated_database)
    init_engine(app.settings.database_url)
    await create_tables()
    await app.initialize()
    await app.data.close()
    app.data = fake_aggregator()
    from profitra.execution.paper import PaperConfig, PaperTradingSimulator

    app.execution.paper = PaperTradingSimulator(
        PaperConfig(partial_fill_probability=0.0, cancel_probability=0.0), app.settings
    )
    async with session_scope() as session:
        session.add(Position(
            id="p1", instrument="BTC/USDT", mode="PAPER", side="BUY",
            amount=1.0, entry_price=100.0, entry_fee=0.1,
            opened_at=utcnow(), status="OPEN",
        ))
        session.add(Trade(
            id="p1", mode="PAPER", instrument="BTC/USDT", side="BUY",
            amount=1.0, entry_price=100.0, entry_fee=0.1,
            pnl=0.0, pnl_pct=0.0, opened_at=utcnow(),
        ))
    return app


async def test_manual_partial_sell_and_cooldown(isolated_database):
    app = await _app(isolated_database)
    try:
        result = await app.manual_sell("p1", 0.4)
        assert result["symbol"] == "BTC/USDT"
        assert result["amount"] == 0.4
        assert await app._cooldown_active()
        async with session_scope() as session:
            row = await session.get(Position, "p1")
            assert row is not None and row.amount == pytest.approx(0.6)
        async with session_scope() as session:
            order = (await session.scalars(
                select(PaperOrder).where(PaperOrder.side == "SELL")
            )).all()[0]
        expected_cash = 1000 + order.filled_amount * order.avg_fill_price - order.fees
        state = await app.portfolio.state()
        assert state.cash == pytest.approx(expected_cash)
    finally:
        await app.data.close()


async def test_manual_sell_rejects_oversized_amount(isolated_database):
    app = await _app(isolated_database)
    try:
        with pytest.raises(ProfitRaError):
            await app.manual_sell("p1", 2.0)
    finally:
        await app.data.close()
