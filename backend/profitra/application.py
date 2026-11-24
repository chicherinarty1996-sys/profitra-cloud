"""Top-level orchestration: wires modules, schedules jobs and runs analysis cycles."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from profitra.ai.core import AICore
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
from profitra.db.repositories import StateRepository
from profitra.exchanges.kraken import KrakenPrivateAdapter
from profitra.execution.engine import ExecutionEngine
from profitra.execution.models import OrderIntent
from profitra.execution.paper import PaperTradingSimulator
from profitra.learning.learner import PerformanceLearner
from profitra.market.analyst import MarketAnalyst
from profitra.market.providers import MarketDataAggregator
from profitra.market.scanner import MarketScanner, Opportunity
from profitra.news.analyst import NewsAnalyst
from profitra.news.sources import RSSNewsSource
from profitra.portfolio.manager import PortfolioManager
from profitra.risk.manager import RiskManager
from profitra.strategies.base import TradeProposal
from profitra.strategies.engine import StrategyEngine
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
        self.ai = AICore(self.settings, self.bus)
        self.registry = StrategyRegistry()
        self.strategies = StrategyEngine(self.registry, self.bus)
        self.backtester = Backtester(BacktestConfig(initial_capital=self.settings.initial_capital))
        self.auditor = PerformanceAuditor(self.bus)
        self.learner = PerformanceLearner(self.settings, self.bus)
        self.portfolio = PortfolioManager(self.settings, self.bus)
        self.risk = RiskManager(self.settings, self.lifecycle, self.bus)
        self.paper = PaperTradingSimulator(settings=self.settings)
        self.exchange: KrakenPrivateAdapter | None = None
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
                self.exchange = KrakenPrivateAdapter(enabled=True)
                self.execution.exchange = self.exchange
                logger.warning("LIVE adapter enabled by owner approval")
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

    async def cycle(self) -> dict[str, Any]:
        """One full research -> proposal -> risk -> execution cycle."""
        async with self._cycle_lock:
            started = utcnow()
            result: dict[str, Any] = {
                "started_at": started.isoformat(), "opportunities": 0,
                "proposals": 0, "submitted": 0, "blocked": 0, "closed": 0, "errors": [],
            }
            try:
                effective_mode = await self.lifecycle.effective_mode()
                min_score = (
                    self.settings.paper_min_opportunity_score
                    if effective_mode == "PAPER" else 0.35
                )
                opportunities = await self.scanner.scan(force=True, min_score=min_score)
                result["opportunities"] = len(opportunities)
                prices = await self.portfolio.latest_prices()
                tickers = {o.symbol: o.ticker for o in opportunities}
                result["closed"] = await self._manage_positions(prices, tickers)
                for opportunity in opportunities[:8]:
                    try:
                        await self._process_opportunity(opportunity, prices, result)
                    except ProfitRaError as exc:
                        result["errors"].append(exc.public())
                    except Exception as exc:  # noqa: BLE001 - isolate per-symbol failures
                        result["errors"].append({"message": str(exc)[:200]})
                await self.portfolio.snapshot(prices)
                learning = await self.learner.run()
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
            "ai": self.ai.stats(),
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
        """Close paper positions on take-profit/stop-loss or a bearish signal."""
        state = await self.portfolio.state(prices)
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
            if entry <= 0:
                continue
            move_pct = (float(getattr(ticker, "last", 0)) - entry) / entry * 100
            reason = ""
            if move_pct >= self.settings.paper_take_profit_pct:
                reason = "take profit"
            elif move_pct <= -self.settings.paper_stop_loss_pct:
                reason = "stop loss"
            elif position["symbol"] in tickers and any(
                o.direction == "SHORT" for o in self.scanner.last_results
                if o.symbol == position["symbol"]
            ):
                reason = "bearish confluence"
            if not reason:
                continue
            execution = await self.execution.close(
                position["id"], ticker, reason=reason  # type: ignore[arg-type]
            )
            if execution.fill is not None:
                closed += 1
                logger.info("paper position closed", extra={
                    "symbol": position["symbol"], "reason": reason, "move_pct": round(move_pct, 3),
                })
        return closed

    async def _process_opportunity(
        self, opportunity: Opportunity, prices: dict[str, float], result: dict[str, Any]
    ) -> None:
        if opportunity.direction == "SHORT":
            # Spot-only: SHORT is an exit signal, never a new short position.
            return
        context = {
            "symbol": opportunity.symbol,
            "analysis": opportunity.analysis.as_dict(),
            "ticker": opportunity.ticker.as_dict(),
            "news": [n for n in self.news.last_items
                     if any(k in (n.get("title") or "").lower()
                            for k in opportunity.symbol.lower().replace("/", " ").split())][:3],
            "portfolio": (await self.portfolio.state(prices)).as_dict(),
            "timestamp": datetime.now(UTC).isoformat(),
        }
        hypothesis = await self.ai.form_hypothesis(context)
        learned = await self.learner.current()
        effective_mode = await self.lifecycle.effective_mode()
        apply_learning = effective_mode == "PAPER" or (
            effective_mode == "LIVE" and await self.lifecycle.live_learning_enabled()
        )
        params = (learned.params or {}) if apply_learning else {}
        min_confidence = float(params.get("min_confidence", 0.30))
        if effective_mode == "PAPER":
            min_confidence = max(min_confidence, self.settings.paper_min_confidence)
        max_spread = float(params.get("max_spread_pct", 1.0))
        if hypothesis.confidence < min_confidence:
            logger.info("skipped by learned confidence rule", extra={
                "symbol": opportunity.symbol, "confidence": hypothesis.confidence,
            })
            return
        if opportunity.ticker.spread_pct > max_spread:
            logger.info("skipped by learned spread rule", extra={"symbol": opportunity.symbol})
            return
        proposals = await self.strategies.propose(
            opportunity.symbol, await self.data.get_candles(opportunity.symbol, 60, 200),
            ai_direction=hypothesis.direction,
            min_consensus=(
                self.settings.paper_consensus_min if effective_mode == "PAPER" else 0.45
            ),
        )
        if (
            not any(p.side == "BUY" for p in proposals)
            and effective_mode == "PAPER"
            and hypothesis.direction != "SHORT"
            and hypothesis.confidence >= self.settings.paper_min_confidence
        ):
            # PAPER-only exploration: collect real execution statistics for the
            # learning loop even when classical strategies are all HOLD.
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
        wanted_side = {"LONG": "BUY", "SHORT": "SELL"}.get(hypothesis.direction, hypothesis.direction)
        matching = [p for p in proposals if p.side == wanted_side]
        proposal = matching[0] if matching else proposals[0]
        if hypothesis.direction != "WAIT" and proposal.side != wanted_side:
            logger.info("AI hypothesis disagrees with strategy consensus; skipping",
                        extra={"symbol": opportunity.symbol})
            return
        instrument = await self._instrument(opportunity.symbol)
        position_pct = (
            self.settings.paper_position_pct if effective_mode == "PAPER" else 0.05
        )
        amount = self._position_size(await self.portfolio.cash(), proposal.strength,
                                     opportunity.ticker.last, instrument, position_pct)
        intent = OrderIntent(
            symbol=opportunity.symbol, side=proposal.side, amount=amount,
            reference_price=opportunity.ticker.last, mode=await self.lifecycle.effective_mode(),
            strategy_id=",".join(proposal.strategies), rationale=" | ".join(proposal.reasons),
            meta={
                "atr_pct": opportunity.analysis.indicators.get("atr_pct", 2.0),
                "confidence": hypothesis.confidence,
                "score": opportunity.analysis.score,
                "spread_pct": opportunity.ticker.spread_pct,
                "ai_direction": hypothesis.direction,
                "exploratory": proposal.strategies == ("quant_exploration",),
            },
        )
        execution = await self.execution.submit(
            intent, opportunity.ticker,
            min_order_size=instrument.get("min_order_size", 0.0),
            fee_pct=instrument.get("fee_pct", 0.26),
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
