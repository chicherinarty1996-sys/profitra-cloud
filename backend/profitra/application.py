"""Top-level orchestration: wires modules, schedules jobs and runs analysis cycles."""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pandas as pd
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from profitra.auditor.auditor import PerformanceAuditor
from profitra.backtesting.engine import BacktestConfig, Backtester
from profitra.config import Settings, get_settings
from profitra.core.errors import ProfitRaError
from profitra.core.events import EventBus, EventType
from profitra.core.lifecycle import HealthReport, LifecycleManager, SystemStatus
from profitra.core.logging import get_logger, setup_logging
from profitra.core.utils import utcnow
from profitra.db.backup import BackupManager
from profitra.db.base import create_tables, init_engine, session_scope
from profitra.db.models import Position as PositionRow
from profitra.db.repositories import SettingsRepository, StateRepository
from profitra.exchanges.bybit import BybitPrivateAdapter
from profitra.execution.engine import ExecutionEngine
from profitra.execution.models import OrderIntent
from profitra.execution.paper import PaperTradingSimulator
from profitra.learning.learner import PerformanceLearner
from profitra.market.analyst import MarketAnalyst
from profitra.market.indicators import atr as atr_indicator
from profitra.market.providers import MarketDataAggregator
from profitra.market.scanner import MarketScanner, Opportunity
from profitra.news.analyst import NewsAnalyst
from profitra.news.sources import RSSNewsSource
from profitra.portfolio.manager import PortfolioManager
from profitra.risk.manager import RiskManager
from profitra.risk.sizing import atr_position_size
from profitra.strategies.base import TradeProposal
from profitra.strategies.engine import StrategyEngine
from profitra.strategies.pairs import PairAnalyzer
from profitra.strategies.registry import StrategyRegistry

logger = get_logger(__name__)


class ProfitRaApplication:
    def __init__(self, settings: Settings | None = None, bus: EventBus | None = None) -> None:
        self.settings = settings or get_settings()
        setup_logging(self.settings.log_level)
        self.bus = bus or EventBus()
        self.lifecycle = LifecycleManager(self.settings, self.bus)
        self.data = MarketDataAggregator(settings=self.settings)
        self.analyst = MarketAnalyst()
        self.scanner = MarketScanner(self.data, self.analyst, self.bus, self.settings)
        self.news = NewsAnalyst(source=RSSNewsSource(self.settings), bus=self.bus, settings=self.settings)
        self.registry = StrategyRegistry()
        self.strategies = StrategyEngine(self.registry, self.bus)
        self.pairs = PairAnalyzer(self.settings)
        self.backtester = Backtester(BacktestConfig(initial_capital=self.settings.initial_capital))
        self.auditor = PerformanceAuditor(self.bus)
        self.learner = PerformanceLearner(self.settings, self.bus)
        self.portfolio = PortfolioManager(self.settings, self.bus)
        self.risk = RiskManager(self.settings, self.lifecycle, self.bus)
        self.paper = PaperTradingSimulator(settings=self.settings)
        self.exchange: BybitPrivateAdapter | None = None
        self.execution = ExecutionEngine(
            self.risk, self.portfolio, self.bus, self.settings, self.paper, self.exchange
        )
        self.backup = BackupManager(self.settings)
        self.scheduler = AsyncIOScheduler(timezone=str(self.settings.timezone))
        self._running = False
        self._initialized = False
        self._cycle_lock = asyncio.Lock()
        self._last_cycle: dict[str, Any] = {}

    @property
    def is_live_mode(self) -> bool:
        return self.settings.is_live

    async def initialize(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        self.settings.state_dir.mkdir(parents=True, exist_ok=True)
        self.settings.backup_dir.mkdir(parents=True, exist_ok=True)
        init_engine(self.settings.database_url)
        await create_tables()
        await self.registry.sync_to_database()
        await self.lifecycle.start()
        if self.is_live_mode:
            # A LIVE adapter is constructed only when all gates are open. Keys are
            # read from the environment and must be trade-only, never withdraw.
            eligibility = await self.lifecycle.live_eligibility()
            if eligibility["eligible"]:
                self.exchange = BybitPrivateAdapter(
                    enabled=True, testnet=self.settings.bybit_testnet,
                    bridge_url=self.settings.bybit_bridge_url,
                    bridge_token=self.settings.bybit_bridge_token,
                )
                self.execution.exchange = self.exchange
                logger.warning("LIVE adapter enabled by owner approval", extra={
                    "exchange": self.settings.exchange_private,
                    "testnet": getattr(self.exchange, "testnet", False),
                })
            else:
                logger.error("LIVE mode requested but gates are closed", extra={"gates": eligibility})
        self._register_health_checks()
        if self.settings.backup_enabled:
            self.scheduler.add_job(self._safe_backup, "interval",
                                   hours=self.settings.backup_interval_hours, id="backup")
        self.scheduler.add_job(self._safe_cycle, "interval",
                               seconds=max(self.settings.market_scan_interval_seconds, 60), id="cycle")
        self.scheduler.add_job(self.lifecycle.health_check, "interval", minutes=5, id="health")
        self.scheduler.add_job(self.execution.reconcile, "interval", minutes=10, id="reconcile")
        self.scheduler.add_job(self._safe_snapshot, "interval", minutes=15, id="snapshot")
        if self.settings.news_enabled:
            self.scheduler.add_job(self._safe_news, "interval",
                                   seconds=max(self.settings.news_check_interval_seconds, 120), id="news")
        await self.execution.reconcile()
        logger.info("PROFITRA initialised", extra={"mode": self.settings.trading_mode.value})

    async def start(self) -> None:
        if self._running:
            return
        await self.initialize()
        if not self.scheduler.running:
            self.scheduler.start()
        await self._safe_cycle()
        self._running = True
        logger.info("PROFITRA started")

    async def stop(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
        await self.data.close()
        if self.exchange:
            await self.exchange.close()
        await self.lifecycle.stop("application shutdown")
        self._running = False
        logger.info("PROFITRA stopped")

    COOLDOWN_KEY = "manual_sell_cooldown_until"

    async def _cooldown_active(self) -> bool:
        async with session_scope() as session:
            raw = await SettingsRepository(session).get(self.COOLDOWN_KEY, "")
        if not raw:
            return False
        try:
            return utcnow() < datetime.fromisoformat(str(raw))
        except ValueError:
            return False

    async def manual_sell(self, position_id: str, amount: float) -> dict[str, Any]:
        """Owner-initiated PAPER sell; blocks new entries for a short cooldown."""
        if await self.lifecycle.effective_mode() != "PAPER":
            raise ProfitRaError("manual sell is only available in PAPER mode")
        if amount <= 0:
            raise ProfitRaError("sell amount must be positive")
        async with session_scope() as session:
            position = await session.get(PositionRow, position_id)
            if position is None or position.status != "OPEN":
                raise ProfitRaError("position is not open")
            symbol = position.instrument
            available = float(position.amount)
        if amount > available + 1e-9:
            raise ProfitRaError(f"sell amount exceeds available {available}")
        ticker = await self.data.get_ticker(symbol)
        price = ticker.last
        if price <= 0:
            raise ProfitRaError("no fresh quote for manual sell")
        instrument = await self._instrument(symbol)
        prices = await self.portfolio.latest_prices()
        realized_before = (await self.portfolio.state(prices)).realized_pnl
        intent = OrderIntent(
            symbol=symbol, side="SELL", amount=amount, reference_price=price,
            mode=await self.lifecycle.effective_mode(), order_type="MARKET",
            strategy_id="manual", rationale="manual sell",
            meta={"closing": True, "position_id": position_id, "manual": True},
        )
        result = await self.execution.submit(
            intent, ticker,
            min_order_size=instrument.get("min_order_size", 0.0),
            fee_pct=instrument.get("fee_pct", 0.26),
            min_order_amount=instrument.get("min_order_amount", 0.0),
            prices=prices,
        )
        if result.status not in ("FILLED", "PARTIAL") or result.fill is None:
            raise ProfitRaError(f"manual sell was not executed: {result.reason or result.status}")
        filled_amount = result.fill.amount
        price = result.fill.price
        realized_after = (await self.portfolio.state(prices)).realized_pnl
        pnl = realized_after - realized_before
        until = utcnow() + timedelta(minutes=self.settings.manual_sell_cooldown_minutes)
        async with session_scope() as session:
            await SettingsRepository(session).set(self.COOLDOWN_KEY, until.isoformat())
        logger.info("manual sell executed", extra={
            "symbol": symbol, "amount": amount, "cooldown_until": until.isoformat(),
        })
        return {
            "symbol": symbol, "amount": filled_amount, "price": price,
            "pnl": round(pnl, 6), "cooldown_until": until.isoformat(),
        }

    async def cycle(self) -> dict[str, Any]:
        """One full research -> proposal -> risk -> execution cycle."""
        async with self._cycle_lock:
            started = utcnow()
            result: dict[str, Any] = {
                "started_at": started.isoformat(), "opportunities": 0,
                "proposals": 0, "submitted": 0, "blocked": 0, "closed": 0, "errors": [],
            }
            await self.lifecycle.sync_from_db()
            if not self.lifecycle.can_trade:
                result["status"] = "halted"
                result["halt_reason"] = (
                    self.lifecycle.emergency_reason or self.lifecycle.pause_reason or ""
                )
                logger.warning("cycle skipped: lifecycle halted", extra={
                    "status": self.lifecycle.status.value, "reason": result["halt_reason"],
                })
                return result
            try:
                effective_mode = await self.lifecycle.effective_mode()
                use_paper_params = (
                    effective_mode == "PAPER"
                    or (effective_mode == "LIVE" and self.settings.live_use_paper_params)
                )
                min_score = (
                    self.settings.paper_min_opportunity_score if use_paper_params else 0.35
                )
                profile = os.getenv("PROFITRA_PROFILE") == "1"
                clock = time.perf_counter
                t0 = clock()
                opportunities = await self.scanner.scan(force=True, min_score=min_score)
                result["opportunities"] = len(opportunities)
                async with session_scope() as session:
                    await StateRepository(session).update(last_scan_at=started)
                if profile:
                    print(f"PROFILE scan {clock() - t0:.1f}", flush=True)
                t0 = clock()
                prices = await self.portfolio.latest_prices()
                tickers = {o.symbol: o.ticker for o in opportunities}
                try:
                    result["closed"] = await self._manage_positions(prices, tickers)
                except Exception as exc:  # noqa: BLE001 - keep the cycle alive
                    result["errors"].append({"stage": "exits", "message": str(exc)[:200]})
                    logger.warning("position management failed", extra={"error": str(exc)[:200]})
                if profile:
                    print(f"PROFILE manage {clock() - t0:.1f}", flush=True)
                t0 = clock()
                cooldown = await self._cooldown_active()
                result["cooldown"] = cooldown
                if cooldown:
                    # Keep watching and managing exits, but open nothing new.
                    result["pairs"] = 0
                    result["grid_adds"] = 0
                else:
                    try:
                        result["pairs"] = await self._process_pairs(prices, result)
                    except Exception as exc:  # noqa: BLE001 - keep the cycle alive
                        result["errors"].append({"stage": "pairs", "message": str(exc)[:200]})
                        result["pairs"] = 0
                    try:
                        result["grid_adds"] = await self._manage_grid_entries(prices, tickers)
                    except Exception as exc:  # noqa: BLE001 - keep the cycle alive
                        result["errors"].append({"stage": "grid", "message": str(exc)[:200]})
                        result["grid_adds"] = 0
                if profile:
                    print(f"PROFILE pairs_grid {clock() - t0:.1f}", flush=True)
                t0 = clock()
                if not cooldown:
                    cycle_state = await self.portfolio.state(prices, mode=await self.lifecycle.effective_mode())
                    for opportunity in opportunities[:self.settings.max_opportunities_per_cycle]:
                        try:
                            await self._process_opportunity(opportunity, prices, result, state=cycle_state)
                        except ProfitRaError as exc:
                            result["errors"].append(exc.public())
                        except Exception as exc:  # noqa: BLE001 - isolate per-symbol failures
                            result["errors"].append({"message": str(exc)[:200]})
                if profile:
                    print(f"PROFILE proposals {clock() - t0:.1f}", flush=True)
                t0 = clock()
                await self.portfolio.snapshot(prices, mode=effective_mode)
                if profile:
                    print(f"PROFILE snapshot {clock() - t0:.1f}", flush=True)
                learning = await self.learner.run()
                if profile:
                    print(f"PROFILE learn {clock() - t0:.1f}", flush=True)
                result["learning"] = {
                    "status": learning.status,
                    "lessons": len(learning.lessons),
                }
            except Exception as exc:  # noqa: BLE001
                result["errors"].append({"message": str(exc)[:200]})
                await self.bus.emit(EventType.CRITICAL_ERROR, error=str(exc)[:200])
            result["finished_at"] = utcnow().isoformat()
            self._last_cycle = result
            return result

    async def status(self) -> dict[str, Any]:
        state = await self.portfolio.state(await self.portfolio.latest_prices())
        eligibility = await self.lifecycle.live_eligibility()
        return {
            "system": await self.lifecycle.snapshot(eligibility),
            "portfolio": state.as_dict(),
            "scanner": {
                "active_source": self.data.active_source,
                "last_results": [o.as_dict() for o in self.scanner.last_results],
            },
            "learning": {
                "status": (await self.learner.current()).status,
                "mode": self.settings.trading_mode.value,
            },
            "news_items": len(self.news.last_items),
            "last_cycle": self._last_cycle,
            "running": self._running,
            "now": utcnow().isoformat(),
        }

    async def health(self) -> dict[str, Any]:
        reports = await self.lifecycle.health_check()
        return {
            "healthy": all(r.healthy or not r.critical for r in reports),
            "status": self.lifecycle.status.value,
            "components": [asdict(r) for r in reports],
        }

    def _register_health_checks(self) -> None:
        async def db_check() -> HealthReport:
            async with session_scope() as session:
                await StateRepository(session).get()
            return HealthReport("database", True)

        async def lifecycle_check() -> HealthReport:
            healthy = self.lifecycle.status != SystemStatus.EMERGENCY_STOPPED
            return HealthReport("lifecycle", healthy, f"status={self.lifecycle.status.value}")

        async def risk_check() -> HealthReport:
            ok = self.risk.limits.max_leverage == 1.0 and not self.risk.limits.allow_margin
            return HealthReport("risk_manager", ok, "limits intact" if ok else "limits compromised", True)

        async def market_check() -> HealthReport:
            snapshot = await self.portfolio.latest_prices()
            ok = bool(snapshot)
            return HealthReport("market_data", ok, f"{len(snapshot)} priced instruments", True)

        async def executor_check() -> HealthReport:
            return HealthReport("execution", True, "paper simulator ready")

        for check in (db_check, lifecycle_check, risk_check, market_check, executor_check):
            self.lifecycle.register(check.__name__.replace("_check", ""), check)

    async def _manage_positions(
        self, prices: dict[str, float], tickers: dict[str, object]
    ) -> int:
        """ATR-based exits: target, stop, trailing stop and bearish confluence."""
        state = await self.portfolio.state(prices, mode=await self.lifecycle.effective_mode())
        closed = 0
        for position in state.positions:
            ticker = tickers.get(position["symbol"])
            if ticker is None:
                try:
                    ticker = await self.data.get_ticker(position["symbol"])
                except Exception as exc:  # noqa: BLE001 - keep until a fresh quote exists
                    logger.warning("cannot manage position without a quote", extra={
                        "symbol": position["symbol"], "error": str(exc)[:120],
                    })
                    continue
            entry = float(position["entry_price"]) or 0
            price = float(getattr(ticker, "last", 0))
            if entry <= 0 or price <= 0:
                continue
            meta = dict(position.get("meta") or {})
            atr = float(meta.get("atr") or 0)
            move = price - entry
            move_atr = move / atr if atr > 0 else 0.0
            move_pct = move / entry * 100

            highest = float(meta.get("highest_price") or max(entry, price))
            if price > highest:
                highest = price
                async with session_scope() as session:
                    row = await session.get(PositionRow, position["id"])
                    if row is not None:
                        row.meta = {**row.meta, "highest_price": highest}
            trail_stop = highest - self.settings.atr_trail_mult * atr if atr > 0 else 0.0

            reason = ""
            if atr > 0 and move_atr >= self.settings.atr_target_mult:
                reason = "atr take profit"
            elif atr > 0 and move_atr <= -self.settings.atr_stop_mult:
                reason = "atr stop loss"
            elif trail_stop > 0 and price > entry and price <= trail_stop:
                reason = "atr trailing stop"
            elif atr <= 0 and move_pct >= self.settings.paper_take_profit_pct:
                reason = "take profit"
            elif atr <= 0 and move_pct <= -self.settings.paper_stop_loss_pct:
                reason = "stop loss"
            elif position["symbol"] in tickers and any(
                o.direction == "SHORT" for o in self.scanner.last_results
                if o.symbol == position["symbol"]
            ):
                reason = "bearish confluence"
            if not reason:
                continue
            execution = await self.execution.close(
                position["id"], ticker, reason=reason, prices=prices  # type: ignore[arg-type]
            )
            if execution.fill is not None and execution.fill.amount > 0:
                closed += 1
                logger.info("paper position closed", extra={
                    "symbol": position["symbol"], "reason": reason,
                    "move_atr": round(move_atr, 3),
                })
            else:
                logger.warning("position exit not executed", extra={
                    "symbol": position["symbol"], "reason": reason,
                    "status": execution.status, "detail": execution.reason,
                })
        return closed

    async def _manage_grid_entries(
        self, prices: dict[str, float], tickers: dict[str, object]
    ) -> int:
        """Add up to N tranches when price moves against the entry by ATR offsets."""
        if not self.settings.grid_enabled:
            return 0
        state = await self.portfolio.state(prices, mode=await self.lifecycle.effective_mode())
        offsets = [float(x) for x in self.settings.grid_offsets.split(",") if x.strip()]
        added = 0
        for position in state.positions:
            meta = dict(position.get("meta") or {})
            grid_id = meta.get("grid_id")
            if not grid_id or position["symbol"].startswith("PAIR"):
                continue
            tranche = int(meta.get("tranche") or 0)
            atr = float(meta.get("atr") or 0)
            if tranche >= min(self.settings.grid_max_tranches, len(offsets)) or atr <= 0:
                continue
            ticker = tickers.get(position["symbol"])
            if ticker is None:
                ticker = await self.data.get_ticker(position["symbol"])
            price = float(getattr(ticker, "last", 0))
            threshold = float(position["entry_price"]) - offsets[tranche] * atr
            if price > threshold:
                continue
            instrument = await self._instrument(position["symbol"])
            regime = str(meta.get("atr_regime") or "NORMAL")
            sized = atr_position_size(
                equity=state.total_equity, cash=state.cash,
                risk_amount=self.risk.limits.adaptive_risk_amount(state.total_equity, regime) * 0.425,
                price=price, atr=atr, stop_mult=self.settings.atr_stop_mult,
                target_mult=self.settings.atr_target_mult,
                max_position=self.risk.limits.adaptive_position(state.total_equity, regime),
                min_order_size=instrument.get("min_order_size", 0.0),
                fee_pct=instrument.get("fee_pct", 0.26),
            )
            if sized.amount <= 0:
                continue
            intent = OrderIntent(
                symbol=position["symbol"], side="BUY", amount=sized.amount,
                reference_price=price, mode=await self.lifecycle.effective_mode(),
                stop_price=sized.stop_price, take_profit=sized.take_profit,
                strategy_id="atr_grid", rationale=f"grid tranche {tranche + 1}",
                meta={
                    **meta, "tranche": tranche + 1, "atr": atr,
                    "atr_regime": regime, "grid_add": True,
                },
            )
            execution = await self.execution.submit(
                intent, ticker, min_order_size=instrument.get("min_order_size", 0.0),
                min_order_amount=instrument.get("min_order_amount", 0.0), prices=prices,
            )
            added += int(execution.status in ("FILLED", "PARTIAL"))
        return added

    async def _process_pairs(self, prices: dict[str, float], result: dict[str, Any]) -> int:
        """Open/close relative-value positions when the pair spread is stretched."""
        if not self.settings.pairs_enabled:
            return 0
        signals = await self.pairs.scan(
            lambda symbol, interval, limit: self.data.get_candles(symbol, interval, limit)
        )
        state = await self.portfolio.state(prices, mode=await self.lifecycle.effective_mode())
        open_pairs = {
            (p.get("meta") or {}).get("pair_id"): p
            for p in state.positions if (p.get("meta") or {}).get("pair_id")
        }
        changed = 0
        for signal in signals:
            pair_id = f"{signal.symbol_a}:{signal.symbol_b}"
            existing = open_pairs.get(pair_id)
            if signal.action == "CLOSE":
                if existing:
                    ticker = await self.data.get_ticker(existing["symbol"])
                    execution = await self.execution.close(
                        existing["id"], ticker, reason="pair spread converged", prices=prices
                    )
                    changed += int(execution.fill is not None)
                continue
            if existing or signal.action == "WAIT" or not signal.buy_symbol:
                continue
            symbol = signal.buy_symbol
            ticker = await self.data.get_ticker(symbol)
            candles = await self.data.get_candles(symbol, 60, 200)
            atr_series = atr_indicator(
                pd.Series([c.high for c in candles]), pd.Series([c.low for c in candles]),
                pd.Series([c.close for c in candles]), self.settings.atr_period,
            )
            atr_value = float(atr_series.dropna().iloc[-1]) if not atr_series.dropna().empty else 0.0
            atr_pct = state.total_equity and atr_value / ticker.last * 100 if ticker.last else 0
            regime = self.risk.limits.regime(float(atr_pct))
            instrument = await self._instrument(symbol)
            sized = atr_position_size(
                equity=state.total_equity, cash=state.cash,
                risk_amount=self.risk.limits.adaptive_risk_amount(state.total_equity, regime) * 0.70,
                price=ticker.last, atr=atr_value,
                stop_mult=self.settings.atr_stop_mult, target_mult=self.settings.atr_target_mult,
                max_position=self.risk.limits.adaptive_position(state.total_equity, regime),
                min_order_size=instrument.get("min_order_size", 0.0),
                fee_pct=instrument.get("fee_pct", 0.26),
            )
            if sized.amount <= 0:
                continue
            intent = OrderIntent(
                symbol=symbol, side="BUY", amount=sized.amount,
                reference_price=ticker.last, mode=await self.lifecycle.effective_mode(),
                stop_price=sized.stop_price, take_profit=sized.take_profit,
                strategy_id="pairs_zscore", rationale=signal.reason,
                meta={
                    "pair_id": pair_id, "zscore": signal.zscore,
                    "atr": atr_value, "atr_pct": atr_pct, "atr_regime": regime,
                },
            )
            execution = await self.execution.submit(
                intent, ticker, min_order_size=instrument.get("min_order_size", 0.0),
                min_order_amount=instrument.get("min_order_amount", 0.0), prices=prices,
            )
            changed += int(execution.status in ("FILLED", "PARTIAL"))
        return changed

    async def _process_opportunity(
        self, opportunity: Opportunity, prices: dict[str, float], result: dict[str, Any],
        state: object | None = None,
    ) -> None:
        if opportunity.direction == "SHORT":
            # Spot-only: SHORT is an exit signal, never a new short position.
            return
        analysis = opportunity.analysis.as_dict()
        score = float(analysis.get("score", 0) or 0)
        confidence = min(float(analysis.get("confidence", 0) or 0), 0.95)
        direction = "LONG" if score > 0 else "SHORT" if score < 0 else "WAIT"
        learned = await self.learner.current()
        effective_mode = await self.lifecycle.effective_mode()
        use_paper_params = (
            effective_mode == "PAPER"
            or (effective_mode == "LIVE" and self.settings.live_use_paper_params)
        )
        apply_learning = effective_mode == "PAPER" or (
            effective_mode == "LIVE" and await self.lifecycle.live_learning_enabled()
        )
        params = (learned.params or {}) if apply_learning else {}
        min_confidence = float(params.get("min_confidence", 0.30))
        if use_paper_params:
            min_confidence = max(min_confidence, self.settings.paper_min_confidence)
        max_spread = float(params.get("max_spread_pct", 1.0))
        if confidence < min_confidence:
            logger.info("skipped by learned confidence rule", extra={
                "symbol": opportunity.symbol, "confidence": confidence,
            })
            return
        if opportunity.ticker.spread_pct > max_spread:
            logger.info("skipped by learned spread rule", extra={"symbol": opportunity.symbol})
            return
        candles = await self.data.get_candles(opportunity.symbol, 60, 200)
        atr_series = atr_indicator(
            pd.Series([c.high for c in candles]),
            pd.Series([c.low for c in candles]),
            pd.Series([c.close for c in candles]),
            self.settings.atr_period,
        )
        atr_value = float(atr_series.dropna().iloc[-1]) if not atr_series.dropna().empty else 0.0
        atr_pct = opportunity.analysis.indicators.get("atr_pct", 2.0)
        regime = self.risk.limits.regime(float(atr_pct))
        proposals = await self.strategies.propose(
            opportunity.symbol, candles,
            direction=direction,
            min_consensus=(
                self.settings.paper_consensus_min if use_paper_params else 0.45
            ),
        )
        if (
            not any(p.side == "BUY" for p in proposals)
            and use_paper_params
            and direction != "SHORT"
            and confidence >= self.settings.paper_min_confidence
        ):
            # Exploratory entry when strategies are all HOLD (PAPER, or LIVE
            # with the owner's live_use_paper_params flag).
            proposals = [TradeProposal(
                symbol=opportunity.symbol, side="BUY",
                strength=min(float(opportunity.analysis.score), 0.6),
                strategies=("quant_exploration",),
                reasons=(f"paper exploration: quant score {opportunity.analysis.score:+.3f}",),
                consensus=float(opportunity.analysis.score),
            )]
            result["exploratory"] = result.get("exploratory", 0) + 1
        proposals.sort(key=lambda p: p.consensus, reverse=True)
        result["proposals"] += len(proposals)
        if not proposals:
            return
        wanted_side = {"LONG": "BUY", "SHORT": "SELL"}.get(direction, direction)
        matching = [p for p in proposals if p.side == wanted_side]
        proposal = matching[0] if matching else proposals[0]
        if direction != "WAIT" and proposal.side != wanted_side:
            logger.info("Signal direction disagrees with strategy consensus; skipping",
                        extra={"symbol": opportunity.symbol})
            return
        instrument = await self._instrument(opportunity.symbol)
        if state is None:
            state = await self.portfolio.state(prices, mode=await self.lifecycle.effective_mode())
        equity = state.total_equity
        risk_budget = self.risk.limits.adaptive_risk_amount(equity, regime) * 0.70
        max_position = self.risk.limits.adaptive_position(equity, regime)
        sized = atr_position_size(
            equity=equity, cash=state.cash, risk_amount=risk_budget,
            price=opportunity.ticker.last, atr=atr_value,
            stop_mult=self.settings.atr_stop_mult,
            target_mult=self.settings.atr_target_mult,
            max_position=max_position,
            min_order_size=instrument.get("min_order_size", 0.0),
            fee_pct=instrument.get("fee_pct", 0.26),
        )
        if sized.amount <= 0:
            logger.info("ATR sizing rejected entry", extra={
                "symbol": opportunity.symbol, "reason": sized.reason,
            })
            return
        intent = OrderIntent(
            symbol=opportunity.symbol, side=proposal.side, amount=sized.amount,
            reference_price=opportunity.ticker.last, mode=await self.lifecycle.effective_mode(),
            stop_price=sized.stop_price if proposal.side == "BUY" else 0,
            take_profit=sized.take_profit if proposal.side == "BUY" else 0,
            strategy_id=",".join(proposal.strategies), rationale=" | ".join(proposal.reasons),
            meta={
                "atr": atr_value, "atr_pct": atr_pct, "atr_regime": regime,
                "atr_stop": sized.stop_price, "atr_target": sized.take_profit,
                "confidence": confidence,
                "score": opportunity.analysis.score,
                "spread_pct": opportunity.ticker.spread_pct,
                "direction": direction,
                "exploratory": proposal.strategies == ("quant_exploration",),
                "grid_id": uuid4().hex if self.settings.grid_enabled else "",
                "tranche": 0,
            },
        )
        execution = await self.execution.submit(
            intent, opportunity.ticker,
            min_order_size=instrument.get("min_order_size", 0.0),
            fee_pct=instrument.get("fee_pct", 0.26),
            min_order_amount=instrument.get("min_order_amount", 0.0),
            prices=prices,
        )
        if execution.status == "BLOCKED":
            result["blocked"] += 1
        elif execution.status in ("FILLED", "PARTIAL", "SENT", "PENDING"):
            result["submitted"] += 1

    async def _instrument(self, symbol: str) -> dict[str, Any]:
        from sqlalchemy import select

        from profitra.db.models import MarketInstrument

        async with session_scope() as session:
            row = await session.scalar(
                select(MarketInstrument).where(MarketInstrument.symbol == symbol)
            )
            if row is None:
                return {"min_order_size": 0.0, "fee_pct": 0.26}
            return {
                "min_order_size": row.min_order_size, "fee_pct": row.fee_pct,
                "price_precision": row.price_precision,
                "min_order_amount": float((row.meta or {}).get("min_order_amount", 0) or 0),
            }

    @staticmethod
    def _position_size(cash: float, strength: float, price: float, instrument: dict[str, Any],
                       position_pct: float = 0.05) -> float:
        if price <= 0:
            return 0.0
        notional = cash * position_pct * max(min(strength, 1.0), 0.2)
        amount = notional / price
        minimum = float(instrument.get("min_order_size", 0.0))
        return amount if amount >= minimum else 0.0

    # -------------------------------------------------------------- safe wrappers
    async def _safe_cycle(self) -> None:
        try:
            await self.cycle()
        except Exception as exc:  # noqa: BLE001
            logger.exception("scheduled cycle failed")
            await self.bus.emit(EventType.CRITICAL_ERROR, error=str(exc)[:200])

    async def _safe_news(self) -> None:
        try:
            await self.news.run()
        except Exception as exc:  # noqa: BLE001
            logger.warning("news job failed", extra={"error": str(exc)[:120]})

    async def _safe_snapshot(self) -> None:
        try:
            await self.portfolio.snapshot(await self.portfolio.latest_prices())
        except Exception as exc:  # noqa: BLE001
            logger.warning("snapshot job failed", extra={"error": str(exc)[:120]})

    async def _safe_backup(self) -> None:
        try:
            await self.backup.backup()
        except Exception as exc:  # noqa: BLE001
            logger.error("backup job failed", extra={"error": str(exc)[:120]})
