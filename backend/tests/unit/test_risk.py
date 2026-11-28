"""Risk Manager must block unsafe trades under every configured scenario."""

from __future__ import annotations

from profitra.core.lifecycle import LifecycleManager
from profitra.risk.manager import RiskContext, RiskManager
from tests.conftest import intent, make_ticker


async def make_risk(bus):
    lifecycle = LifecycleManager(bus=bus)
    await lifecycle.start()
    return RiskManager(lifecycle=lifecycle, bus=bus)


async def base_context(ticker=None, **overrides):
    ctx = RiskContext(
        equity=1000.0, cash=500.0, peak_equity=1000.0,
        daily_realized_pnl=0.0, ticker=ticker or make_ticker(),
        min_order_size=0.001, fee_pct=0.26,
    )
    for key, value in overrides.items():
        setattr(ctx, key, value)
    return ctx


async def test_safe_trade_approved(bus):
    risk = await make_risk(bus)
    decision = await risk.evaluate(intent(), await base_context())
    assert decision.approved, decision.reason
    assert all(decision.checks.values())


async def test_excessive_risk_blocked(bus):
    risk = await make_risk(bus)
    # 1% of 1000 = 10; this intends to risk 20.
    order = intent(amount=1.0, reference_price=100.0, stop_price=80.0)
    decision = await risk.evaluate(order, await base_context(cash=2000))
    assert not decision.approved
    assert decision.checks["risk_per_trade"] is False


async def test_daily_loss_limit_blocks(bus):
    risk = await make_risk(bus)
    decision = await risk.evaluate(intent(), await base_context(daily_realized_pnl=-25.0))
    assert not decision.approved
    assert decision.checks["daily_loss_limit"] is False


async def test_max_drawdown_blocks(bus):
    risk = await make_risk(bus)
    decision = await risk.evaluate(intent(), await base_context(equity=880.0, peak_equity=1000.0))
    assert not decision.approved
    assert decision.checks["max_drawdown"] is False


async def test_insufficient_balance_and_minimum_size(bus):
    risk = await make_risk(bus)
    low = await risk.evaluate(intent(), await base_context(cash=1.0))
    assert not low.approved
    assert low.checks["sufficient_balance"] is False
    tiny = await risk.evaluate(intent(amount=0.00001), await base_context())
    assert not tiny.approved
    assert tiny.checks["minimum_order_size"] is False


async def test_exchange_minimum_notional_blocks_small_order(bus):
    risk = await make_risk(bus)
    ctx = await base_context(min_order_amount=5.0)
    decision = await risk.evaluate(intent(amount=0.01), ctx)
    assert not decision.approved
    assert decision.checks["minimum_notional"] is False
    assert "5" in decision.reason


async def test_stale_quote_blocked(bus):
    risk = await make_risk(bus)
    stale = make_ticker(age_seconds=600)
    decision = await risk.evaluate(intent(), await base_context(ticker=stale))
    assert not decision.approved
    assert decision.checks["fresh_quote"] is False


async def test_leverage_margin_futures_blocked(bus):
    risk = await make_risk(bus)
    for meta in ({"leverage": 5}, {"margin": True}, {"futures": True}, {"options": True}):
        decision = await risk.evaluate(intent(meta=meta), await base_context())
        assert not decision.approved, meta


async def test_short_selling_and_duplicates_blocked(bus):
    risk = await make_risk(bus)
    short = await risk.evaluate(intent(side="SELL"), await base_context())
    assert not short.approved
    duplicate = await risk.evaluate(intent(), await base_context(duplicate=True))
    assert not duplicate.approved


async def test_risk_reducing_close_is_allowed(bus):
    risk = await make_risk(bus)
    ctx = await base_context(
        positions=[{"symbol": "BTC/USDT", "amount": 0.1, "entry_price": 100.0}],
        cash=100.0,
    )
    decision = await risk.evaluate(
        intent(side="SELL", amount=0.1, meta={"closing": True}), ctx
    )
    assert decision.approved, decision.reason
    assert decision.details["is_risk_reducing_close"] is True


async def test_risk_reducing_close_allowed_with_low_cash_and_dust(bus):
    risk = await make_risk(bus)
    ctx = await base_context(
        positions=[{"symbol": "BTC/USDT", "amount": 0.005, "entry_price": 100.0}],
        cash=0.0,
    )
    decision = await risk.evaluate(
        intent(side="SELL", amount=0.005, meta={"closing": True}), ctx
    )
    assert decision.approved, decision.reason
    assert decision.checks["sufficient_balance"] is True
    assert decision.checks["minimum_notional"] is True


async def test_runtime_mode_mismatch_blocks_order(bus):
    risk = await make_risk(bus)

    async def live_mode():
        return "LIVE"

    risk.lifecycle.effective_mode = live_mode  # type: ignore[method-assign]
    decision = await risk.evaluate(intent(), await base_context())
    assert not decision.approved
    assert decision.checks["runtime_mode_match"] is False


async def test_oversized_and_cross_mode_close_blocked(bus):
    risk = await make_risk(bus)
    ctx = await base_context(
        positions=[
            {"symbol": "BTC/USDT", "amount": 0.1, "entry_price": 100.0, "mode": "PAPER"}
        ],
        cash=100.0,
    )
    oversized = await risk.evaluate(
        intent(side="SELL", amount=0.2, meta={"closing": True}), ctx
    )
    assert not oversized.approved
    assert oversized.checks["close_amount_within_position"] is False
    cross_mode = await risk.evaluate(
        intent(side="SELL", amount=0.1, mode="LIVE", meta={"closing": True}), ctx
    )
    assert not cross_mode.approved
    assert cross_mode.checks["no_short_selling"] is False


async def test_paused_system_blocks_all_orders(bus):
    risk = await make_risk(bus)
    await risk.lifecycle.pause("maintenance")
    decision = await risk.evaluate(intent(), await base_context())
    assert not decision.approved
    assert decision.checks["system_running"] is False
