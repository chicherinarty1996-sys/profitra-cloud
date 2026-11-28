"""Protected FastAPI surface for PROFITRA. No secrets appear in any response."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from profitra.api.auth import Principal, verify_auth
from profitra.application import ProfitRaApplication
from profitra.config import Settings, get_settings
from profitra.core.errors import ProfitRaError
from profitra.db.base import session_scope
from profitra.db.models import RiskEvent
from profitra.db.repositories import EventRepository


class ControlRequest(BaseModel):
    reason: str = Field(default="operator request", max_length=300)
    idempotency_key: str | None = None


class BacktestRequest(BaseModel):
    strategy_id: str
    symbol: str = "BTC/USDT"
    interval_minutes: int = 60
    limit: int = Field(default=200, ge=50, le=720)


class LiveApprovalRequest(BaseModel):
    # Legacy clients may still send user_id; it can only select an already
    # allow-listed owner, never grant authority by itself.
    user_id: int | None = None
    confirm_phrase: str = Field(default="", max_length=100)


class StrategyStatusRequest(BaseModel):
    status: str
    confirm_phrase: str = Field(default="", max_length=100)
    reason: str = Field(default="", max_length=300)


async def _audit(
    actor: str, action: str, target: str, after: dict[str, Any], *, outcome: str = "OK"
) -> None:
    """Every state-changing control leaves a durable, attributable audit trail."""
    async with session_scope() as session:
        await EventRepository(session).audit(
            actor=actor, action=action, target=target, after=after, outcome=outcome,
        )


@asynccontextmanager
async def lifespan(fastapi_app: FastAPI):
    app: ProfitRaApplication = fastapi_app.state.profitra
    await app.start()
    yield
    await app.stop()


def create_app(app: ProfitRaApplication | None = None, settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    application = app or ProfitRaApplication(settings)
    fastapi = FastAPI(
        title="PROFITRA API",
        version="0.1.0",
        description=(
            "Autonomous trading platform API. All state-changing endpoints require a bearer token. "
            "Risk limits are read-only by design."
        ),
        lifespan=lifespan,
        swagger_ui_parameters={"persistAuthorization": True},
    )
    fastapi.state.profitra = application
    fastapi.state.settings = settings

    router = APIRouter(prefix="/api")
    protected = [Depends(verify_auth)]
    p = application.portfolio

    # ---------------------------------------------------------------- system
    @router.get("/system/status", dependencies=protected)
    async def system_status() -> dict[str, Any]:
        return await application.status()

    @router.get("/system/health")
    async def system_health() -> dict[str, Any]:
        report = await application.health()
        # Public endpoint: never return raw exception/detail strings from checks.
        components = []
        for component in report["components"]:
            if isinstance(component, dict):
                name, healthy = component.get("name"), component.get("healthy")
            else:
                name, healthy = component.name, component.healthy
            components.append({"name": name, "healthy": bool(healthy)})
        return {
            "healthy": bool(report["healthy"]),
            "status": report["status"],
            "components": components,
        }

    @router.post("/system/pause", dependencies=protected)
    async def pause(
        body: ControlRequest, principal: Principal = Depends(verify_auth)
    ) -> dict[str, Any]:
        try:
            await application.lifecycle.pause(body.reason)
        except ProfitRaError as exc:
            await _audit(principal.actor, "API_SYSTEM_PAUSED", "lifecycle",
                         {"reason": body.reason, "error": exc.message}, outcome="DENIED")
            raise HTTPException(status_code=400, detail=exc.public()) from exc
        await _audit(principal.actor, "API_SYSTEM_PAUSED", "lifecycle",
                     {"status": application.lifecycle.status.value, "reason": body.reason})
        return {"status": application.lifecycle.status.value, "reason": body.reason}

    @router.post("/system/resume", dependencies=protected)
    async def resume(principal: Principal = Depends(verify_auth)) -> dict[str, Any]:
        try:
            await application.lifecycle.resume()
        except ProfitRaError as exc:
            await _audit(principal.actor, "API_SYSTEM_RESUMED", "lifecycle",
                         {"error": exc.message}, outcome="DENIED")
            raise HTTPException(status_code=400, detail=exc.public()) from exc
        await _audit(principal.actor, "API_SYSTEM_RESUMED", "lifecycle",
                     {"status": application.lifecycle.status.value})
        return {"status": application.lifecycle.status.value}

    @router.post("/system/stop", dependencies=protected)
    async def emergency_stop(
        body: ControlRequest, principal: Principal = Depends(verify_auth)
    ) -> dict[str, Any]:
        await application.lifecycle.emergency_stop(body.reason)
        await _audit(principal.actor, "API_EMERGENCY_STOP", "lifecycle",
                     {"status": application.lifecycle.status.value, "reason": body.reason})
        return {"status": application.lifecycle.status.value, "reason": body.reason}

    @router.post("/system/reset-stop", dependencies=protected)
    async def reset_stop(
        confirmation: ControlRequest, principal: Principal = Depends(verify_auth)
    ) -> dict[str, Any]:
        try:
            await application.lifecycle.reset_emergency_stop(
                owner_confirmed=confirmation.reason.strip().lower() == "owner confirmed"
            )
        except ProfitRaError as exc:
            await _audit(principal.actor, "API_EMERGENCY_STOP_RESET", "lifecycle",
                         {"error": exc.message}, outcome="DENIED")
            raise HTTPException(status_code=400, detail=exc.public()) from exc
        await _audit(principal.actor, "API_EMERGENCY_STOP_RESET", "lifecycle",
                     {"status": application.lifecycle.status.value})
        return {"status": application.lifecycle.status.value}

    @router.get("/system/mode", dependencies=protected)
    async def current_mode() -> dict[str, Any]:
        return {
            "mode": await application.lifecycle.effective_mode(),
            "eligibility": await application.lifecycle.live_eligibility(),
            "live_learning_promotion": await application.lifecycle.live_learning_enabled(),
        }

    @router.post("/system/mode", dependencies=protected)
    async def switch_mode(
        body: ControlRequest, principal: Principal = Depends(verify_auth)
    ) -> dict[str, Any]:
        mode = body.reason.strip().upper()
        if mode not in ("PAPER", "LIVE"):
            raise HTTPException(400, "reason must be PAPER or LIVE")
        try:
            result = await application.lifecycle.request_mode(mode, user_id=0, api_owner=True)
        except ProfitRaError as exc:
            await _audit(principal.actor, "API_TRADING_MODE_CHANGE", "runtime_trading_mode",
                         {"mode": mode, "error": exc.message}, outcome="DENIED")
            raise HTTPException(status_code=400, detail=exc.public()) from exc
        await _audit(principal.actor, "API_TRADING_MODE_CHANGE", "runtime_trading_mode",
                     {"mode": result["mode"]})
        return result

    @router.post("/system/cycle", dependencies=protected)
    async def run_cycle(principal: Principal = Depends(verify_auth)) -> dict[str, Any]:
        result = await application.cycle()
        await _audit(principal.actor, "API_CYCLE_TRIGGERED", "system",
                     {"opportunities": result.get("opportunities", 0),
                      "submitted": result.get("submitted", 0)})
        return result

    @router.post("/system/live-approval", dependencies=protected)
    async def live_approval(
        body: LiveApprovalRequest, principal: Principal = Depends(verify_auth)
    ) -> dict[str, Any]:
        if body.confirm_phrase.strip().upper() != "I ACCEPT THE RISK OF LIVE TRADING":
            raise HTTPException(status_code=400, detail="confirmation phrase does not match")
        owners = settings.allowed_telegram_user_ids
        if not owners:
            # Without an owner allow-list there is no trusted actor to bind the
            # approval to. Fail closed instead of accepting an arbitrary id.
            await _audit(principal.actor, "API_LIVE_APPROVAL", "system_state",
                         {"user_id": body.user_id}, outcome="DENIED")
            raise HTTPException(status_code=403, detail="no owner allow-list configured; LIVE approval is closed")
        if body.user_id is None:
            if len(owners) != 1:
                raise HTTPException(status_code=400, detail="user_id is required when multiple owners are configured")
            owner_id = next(iter(owners))
        elif body.user_id not in owners:
            await _audit(principal.actor, "API_LIVE_APPROVAL", "system_state",
                         {"user_id": body.user_id}, outcome="DENIED")
            raise HTTPException(status_code=403, detail="user is not in the owner allow-list")
        else:
            owner_id = body.user_id
        try:
            result = await application.risk.approve_live_owner(user_id=owner_id)
        except ProfitRaError as exc:
            await _audit(principal.actor, "API_LIVE_APPROVAL", "system_state",
                         {"user_id": owner_id, "error": exc.message}, outcome="DENIED")
            raise HTTPException(status_code=400, detail=exc.public()) from exc
        await _audit(principal.actor, "API_LIVE_APPROVAL", "system_state",
                     {"owner_id": owner_id, "eligible": result.get("eligible", False)})
        return result

    # -------------------------------------------------------------- portfolio
    @router.get("/portfolio", dependencies=protected)
    async def portfolio() -> dict[str, Any]:
        return (await p.state(await p.latest_prices())).as_dict()

    @router.get("/portfolio/balance", dependencies=protected)
    async def balance() -> dict[str, Any]:
        state = await p.state(await p.latest_prices())
        return {
            "cash": state.cash, "equity": state.total_equity,
            "invested": state.positions_value, "currency": state.currency,
        }

    @router.get("/portfolio/positions", dependencies=protected)
    async def positions() -> list[dict[str, Any]]:
        return (await p.state(await p.latest_prices())).positions

    @router.get("/portfolio/history", dependencies=protected)
    async def portfolio_history() -> list[dict[str, Any]]:
        return await p.history()

    @router.get("/portfolio/performance", dependencies=protected)
    async def portfolio_performance() -> dict[str, Any]:
        from profitra.backtesting.metrics import compute_metrics

        history = await p.history()
        trades = await p.trades()
        equity = [row["equity"] for row in history] or [float(settings.initial_capital)]
        return compute_metrics(equity, trades)

    @router.get("/portfolio/trades", dependencies=protected)
    async def trades() -> list[dict[str, Any]]:
        return await p.trades()

    @router.get("/portfolio/export", dependencies=protected)
    async def export_csv() -> dict[str, Any]:
        from profitra.core.utils import utcnow

        rows = await p.trades(limit=10_000)
        header = "id,symbol,side,amount,entry_price,exit_price,entry_fee,exit_fee,pnl,pnl_pct,opened_at,closed_at\n"
        lines = [header]
        for r in rows:
            lines.append(",".join(str(r.get(k, "") if r.get(k) is not None else "") for k in (
                "id", "symbol", "side", "amount", "entry_price", "exit_price",
                "entry_fee", "exit_fee", "pnl", "pnl_pct", "opened_at", "closed_at",
            )) + "\n")
        return {
            "filename": f"profitra_trades_{utcnow().strftime('%Y%m%d')}.csv",
            "content": "".join(lines),
            "disclaimer": "Operational export, not an official tax document.",
        }

    # ----------------------------------------------------------------- market
    @router.get("/markets", dependencies=protected)
    async def markets() -> dict[str, Any]:
        prices = await p.latest_prices()
        return {
            "instruments": [{"symbol": k, "last": v} for k, v in prices.items()],
            "active_source": application.data.active_source,
        }

    @router.get("/markets/prices", dependencies=protected)
    async def market_prices() -> dict[str, float]:
        return await p.latest_prices()

    @router.get("/markets/instruments", dependencies=protected)
    async def instruments() -> list[dict[str, Any]]:
        from profitra.db.base import session_scope
        from profitra.db.models import MarketInstrument

        async with session_scope() as session:
            rows = (await session.scalars(select(MarketInstrument))).all()
        return [{
            "id": r.id, "exchange": r.exchange, "symbol": r.symbol,
            "base": r.base, "quote": r.quote, "status": r.status,
            "min_order_size": r.min_order_size, "fee_pct": r.fee_pct,
        } for r in rows]

    @router.get("/markets/opportunities", dependencies=protected)
    async def opportunities() -> list[dict[str, Any]]:
        return [o.as_dict() for o in application.scanner.last_results]

    @router.get("/markets/scanner", dependencies=protected)
    async def scanner_status() -> dict[str, Any]:
        return {
            "last_results": [o.as_dict() for o in application.scanner.last_results],
            "active_source": application.data.active_source,
            "interval_seconds": settings.market_scan_interval_seconds,
        }

    @router.post("/markets/scanner/run", dependencies=protected)
    async def run_scanner() -> list[dict[str, Any]]:
        return [o.as_dict() for o in await application.scanner.scan(force=True)]

    # -------------------------------------------------------------- strategies
    @router.get("/strategies", dependencies=protected)
    async def strategies() -> list[dict[str, Any]]:
        states = await application.registry.states()
        return [
            {**s.metadata(), "status": states.get(s.id, {}).get("status", "RESEARCH"),
             "is_active": states.get(s.id, {}).get("is_active", False)}
            for s in application.registry.all()
        ]

    @router.post("/strategies/backtest", dependencies=protected)
    async def backtest(body: BacktestRequest) -> dict[str, Any]:
        strategy_obj = application.registry.get(body.strategy_id)
        if strategy_obj is None:
            raise HTTPException(404, "unknown strategy")
        candles = await application.data.get_candles(body.symbol, body.interval_minutes, body.limit)
        result = application.backtester.run(strategy_obj, candles, dataset="on_demand")
        await application.auditor.save_backtest(result)
        return result.as_dict()

    @router.post("/strategies/validate", dependencies=protected)
    async def validate_strategy(body: BacktestRequest) -> dict[str, Any]:
        """Train/validation/walk-forward check for a research strategy only.

        This does NOT validate the deployed PAPER policy (exploratory entries,
        ATR exits, grid/pairs and risk gates are not replayed here).
        """
        strategy_obj = application.registry.get(body.strategy_id)
        if strategy_obj is None:
            raise HTTPException(404, "unknown strategy")
        candles = await application.data.get_candles(body.symbol, body.interval_minutes, body.limit)
        return {
            "scope": "research_strategy_signals_only",
            "note": "Does not validate deployed PAPER entries, exits or risk gates.",
            **application.backtester.validate(strategy_obj, candles),
        }

    @router.get("/strategies/results", dependencies=protected)
    async def strategy_results() -> list[dict[str, Any]]:
        from profitra.db.models import BacktestResult as Row

        async with session_scope() as session:
            rows = (await session.scalars(
                select(Row).order_by(Row.id.desc()).limit(50)
            )).all()
        return [{
            "id": r.id, "strategy_id": r.strategy_id, "dataset": r.dataset,
            "metrics": r.metrics, "created_at": r.created_at.isoformat(),
        } for r in rows]

    @router.get("/strategies/active", dependencies=protected)
    async def active_strategies() -> list[dict[str, Any]]:
        states = await application.registry.states()
        return [{"id": k, **v} for k, v in states.items() if v["is_active"]]

    @router.post("/strategies/{strategy_id}/status", dependencies=protected)
    async def change_strategy_status(strategy_id: str, body: StrategyStatusRequest) -> dict[str, Any]:
        """Owner-only, explicit promotion. Backtests and audits never promote automatically."""
        from profitra.strategies.registry import STATUS_ORDER

        if body.confirm_phrase != "OWNER APPROVES STRATEGY STATUS CHANGE":
            raise HTTPException(400, "confirmation phrase does not match")
        if body.status not in STATUS_ORDER:
            raise HTTPException(400, "unknown status")
        if application.registry.get(strategy_id) is None:
            raise HTTPException(404, "unknown strategy")
        if body.status == "ADMITTED":
            results = await application.registry.states()
            if results.get(strategy_id, {}).get("status") != "PAPER":
                raise HTTPException(400, "strategy must complete PAPER Trading before ADMITTED")
        async with session_scope() as session:
            await EventRepository(session).audit(
                actor="api:owner", action="STRATEGY_STATUS_CHANGE", target=strategy_id,
                after={"status": body.status, "reason": body.reason},
            )
        await application.registry.set_status(strategy_id, body.status)
        return {"strategy_id": strategy_id, "status": body.status}

    @router.get("/strategies/{strategy_id}", dependencies=protected)
    async def strategy(strategy_id: str) -> dict[str, Any]:
        item = application.registry.get(strategy_id)
        if item is None:
            raise HTTPException(404, "unknown strategy")
        states = await application.registry.states()
        return {**item.metadata(), "status": states.get(strategy_id, {}).get("status")}

    # -------------------------------------------------------------------- risk
    @router.get("/risk/status", dependencies=protected)
    async def risk_status() -> dict[str, Any]:
        state = await p.state(await p.latest_prices())
        return {
            "lifecycle": await application.lifecycle.snapshot(),
            "can_trade": application.lifecycle.can_trade,
            "equity": state.total_equity, "drawdown_pct": state.drawdown_pct,
            "eligibility": await application.lifecycle.live_eligibility(),
        }

    @router.get("/risk/limits", dependencies=protected)
    async def risk_limits() -> dict[str, Any]:
        return application.risk.limits.as_dict()

    @router.get("/risk/events", dependencies=protected)
    async def risk_events() -> list[dict[str, Any]]:
        async with session_scope() as session:
            rows = (await session.scalars(
                select(RiskEvent).order_by(RiskEvent.id.desc()).limit(100)
            )).all()
        return [{
            "id": r.id, "ts": r.ts.isoformat(), "type": r.event_type,
            "decision": r.decision, "reason": r.reason, "details": r.details,
        } for r in rows]

    # ---------------------------------------------------------------- learning
    @router.get("/learning/lessons", dependencies=protected)
    async def learning_lessons() -> dict[str, Any]:
        return (await application.learner.current()).as_dict()

    @router.post("/learning/promote", dependencies=protected)
    async def promote_learning(body: ControlRequest) -> dict[str, Any]:
        if body.reason.strip().upper() != "I ACCEPT LIVE RISK":
            raise HTTPException(400, "confirmation phrase does not match")
        try:
            return await application.lifecycle.promote_learning(user_id=0, api_owner=True)
        except ProfitRaError as exc:
            raise HTTPException(status_code=400, detail=exc.public()) from exc

    @router.get("/learning/status", dependencies=protected)
    async def learning_status() -> dict[str, Any]:
        report = await application.learner.current()
        return {
            "status": report.status, "mode": report.mode,
            "lessons": len(report.lessons), "params": report.params,
            "live_applies": False,
        }

    # ----------------------------------------------------------------- trading
    @router.get("/trading/orders", dependencies=protected)
    async def orders() -> list[dict[str, Any]]:
        from profitra.db.models import PaperOrder

        async with session_scope() as session:
            rows = (await session.scalars(
                select(PaperOrder).order_by(PaperOrder.created_at.desc()).limit(100)
            )).all()
        return [{
            "id": r.id, "symbol": r.instrument, "side": r.side,
            "amount": r.amount, "status": r.status, "filled_amount": r.filled_amount,
            "avg_fill_price": r.avg_fill_price, "fees": r.fees,
        } for r in rows]

    @router.get("/trading/history", dependencies=protected)
    async def trading_history() -> list[dict[str, Any]]:
        return await p.trades()

    @router.get("/trading/paper/status", dependencies=protected)
    async def paper_status() -> dict[str, Any]:
        return {
            "mode": settings.trading_mode.value,
            "simulator": {
                "slippage_pct": application.paper.config.slippage_pct,
                "partial_fill_probability": application.paper.config.partial_fill_probability,
                "cancel_probability": application.paper.config.cancel_probability,
                "fee_pct": application.paper.config.fee_pct,
            },
            "live_enabled": settings.is_live,
            "paper_started_at": await _paper_started(),
        }

    # -------------------------------------------------------- news / misc
    @router.get("/news", dependencies=protected)
    async def news() -> list[dict[str, Any]]:
        return application.news.last_items

    @router.get("/system/config", dependencies=protected)
    async def public_config() -> dict[str, Any]:
        return settings.public_dict()

    @router.get("/system/events", dependencies=protected)
    async def system_events() -> list[dict[str, Any]]:
        from profitra.db.models import SystemEvent

        async with session_scope() as session:
            rows = (await session.scalars(
                select(SystemEvent).order_by(SystemEvent.id.desc()).limit(100)
            )).all()
        return [{
            "ts": r.ts.isoformat(), "level": r.level,
            "event": r.event, "message": r.message,
        } for r in rows]

    fastapi.include_router(router)

    @fastapi.exception_handler(ProfitRaError)
    async def domain_error_handler(request: Request, exc: ProfitRaError):
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=400, content=exc.public())

    return fastapi


async def _paper_started() -> str | None:
    async with session_scope() as session:
        from profitra.db.repositories import StateRepository

        state = await StateRepository(session).get()
    return state.paper_started_at.isoformat() if state.paper_started_at else None
