"""One-shot cloud worker for GitHub Actions.

The engine is event-driven: each scheduled GitHub Actions run initialises the
database, processes owner commands queued by the Telegram Worker, performs one
analysis cycle and publishes a compact state snapshot to Cloudflare D1. There is
no long-lived process and no user computer involved.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select

from profitra.application import ProfitRaApplication
from profitra.backtesting.metrics import compute_metrics
from profitra.config import get_settings
from profitra.core.errors import ProfitRaError
from profitra.core.logging import get_logger
from profitra.core.utils import utcnow
from profitra.db.base import create_tables, init_engine, session_scope
from profitra.db.models import (
    AuditLog,
    BacktestResult,
    LiveOrder,
    MarketInstrument,
    NewsItem,
    PaperOrder,
    RiskEvent,
    SystemEvent,
    Trade,
)
from profitra.db.models import (
    Strategy as StrategyRow,
)
from profitra.db.repositories import EventRepository
from profitra.portfolio.maintenance import prune_old_candles

logger = get_logger(__name__)


class D1Client:
    """Minimal Cloudflare D1 REST client used only by the scheduled runner."""

    def __init__(
        self, account_id: str, database_id: str, token: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.account_id = account_id
        self.database_id = database_id
        self.token = token
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(20.0))
        self.url = (
            "https://api.cloudflare.com/client/v4/accounts/"
            f"{account_id}/d1/database/{database_id}/query"
        )

    @classmethod
    def from_env(cls) -> D1Client | None:
        account = os.getenv("PROFITRA_CF_ACCOUNT_ID", "")
        database = os.getenv("PROFITRA_CF_D1_ID", "")
        token = os.getenv("PROFITRA_CF_API_TOKEN", "")
        if not all((account, database, token)):
            logger.warning("Cloudflare D1 sync is not configured; running without web/telemetry state")
            return None
        return cls(account, database, token)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def query(self, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"sql": sql}
        if params:
            payload["params"] = [
                json.dumps(p, ensure_ascii=False) if isinstance(p, (dict, list)) else p
                for p in params
            ]
        response = await self._client.post(
            self.url, json=payload,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        response.raise_for_status()
        body = response.json()
        if not body.get("success"):
            raise RuntimeError(f"D1 query failed: {str(body.get('errors'))[:200]}")
        results = body.get("result") or []
        return list(results[0].get("results") or []) if results else []


async def ensure_command_schema(d1: D1Client) -> None:
    """Add the owner-id column to databases created before this release."""
    try:
        await d1.query("ALTER TABLE commands ADD COLUMN user_id TEXT NOT NULL DEFAULT ''")
    except Exception as exc:  # noqa: BLE001 - duplicate column is the expected outcome
        logger.debug("commands.user_id migration skipped", extra={"error": str(exc)[:120]})


PRIVILEGED_COMMANDS = frozenset({
    "pause", "resume", "stop", "reset_stop", "mode_paper", "mode_live",
    "approve_live", "learning_promote", "sell",
})


async def process_commands(app: ProfitRaApplication, d1: D1Client) -> list[dict[str, Any]]:
    await ensure_command_schema(d1)
    rows = await d1.query(
        "SELECT id, command, args, user_id, status FROM commands "
        "WHERE status = 'PENDING' ORDER BY id LIMIT 5"
    )
    processed: list[dict[str, Any]] = []
    allowed = {int(x) for x in app.settings.allowed_telegram_user_ids}
    for row in rows:
        claimed = await d1.query(
            "UPDATE commands SET status = 'RUNNING' WHERE id = ? AND status = 'PENDING' "
            "RETURNING id",
            [row["id"]],
        )
        if not claimed:
            continue  # another runner claimed it first
        command = str(row.get("command", ""))
        args = str(row.get("args", ""))
        raw_owner = str(row.get("user_id", "") or "")
        if not raw_owner.isdigit() and args.strip().isdigit():
            raw_owner = args.strip()  # legacy commands stored the id in args
        owner_id = int(raw_owner) if raw_owner.isdigit() else 0
        actor = f"telegram:{owner_id}"
        result = "OK"
        failed = False

        if command in PRIVILEGED_COMMANDS and (not allowed or owner_id not in allowed):
            result = "UNAUTHORIZED"
            failed = True
        elif command == "reset_stop" and "owner confirmed" not in args.lower():
            result = "ERROR: owner confirmation required"
            failed = True
        else:
            try:
                if command == "pause":
                    await app.lifecycle.pause(args or "telegram command")
                elif command == "resume":
                    await app.lifecycle.resume()
                elif command == "stop":
                    await app.lifecycle.emergency_stop(args or "telegram emergency stop")
                elif command == "reset_stop":
                    await app.lifecycle.reset_emergency_stop(owner_confirmed=True)
                elif command == "scan":
                    await app.scanner.scan(force=True)
                elif command == "cycle":
                    await app.cycle()
                elif command in ("mode_paper", "mode_live"):
                    await app.lifecycle.request_mode(
                        "LIVE" if command == "mode_live" else "PAPER", user_id=owner_id
                    )
                elif command == "sell":
                    position_id, raw_amount = (args.split(":", 1) + [""])[:2]
                    sold = await app.manual_sell(position_id, float(raw_amount))
                    result = f"OK {sold['symbol']} {sold['amount']}"
                elif command == "approve_live":
                    await app.lifecycle.approve_live(user_id=owner_id)
                elif command == "learning_promote":
                    await app.lifecycle.promote_learning(user_id=owner_id)
                else:
                    result = "UNKNOWN_COMMAND"
            except ProfitRaError as exc:
                public = exc.public()
                result = f"BLOCKED: {public['message']}"
                logger.warning("command blocked", extra={
                    "command": command, "code": public["code"], "details": public["details"],
                })
                failed = True
            except Exception as exc:  # noqa: BLE001 - one bad command must not stop the cycle
                result = f"ERROR: {exc.__class__.__name__}"
                failed = True

        async with session_scope() as session:
            await EventRepository(session).audit(
                actor=actor, action=command.upper(), target="d1_command",
                after={"result": result, "owner_id": owner_id},
            )
        await d1.query(
            "UPDATE commands SET status = ?, result = ?, processed_at = ? WHERE id = ?",
            ["FAILED" if failed else "DONE", result, utcnow().isoformat(), row["id"]],
        )
        processed.append({"command": command, "result": result})
    return processed


async def build_state(app: ProfitRaApplication) -> dict[str, Any]:
    """Build the JSON payload served by the Cloudflare read-only API."""
    status = await app.status()
    prices = await app.portfolio.latest_prices()
    portfolio_state = status["portfolio"]
    health = await app.health()
    eligibility = await app.lifecycle.live_eligibility()

    async with session_scope() as session:
        instruments = (await session.scalars(select(MarketInstrument))).all()
        strategies = (await session.scalars(select(StrategyRow))).all()
        backtests = (await session.scalars(
            select(BacktestResult).order_by(BacktestResult.id.desc()).limit(30)
        )).all()
        risks = (await session.scalars(
            select(RiskEvent).order_by(RiskEvent.id.desc()).limit(50)
        )).all()
        news = (await session.scalars(select(NewsItem).order_by(NewsItem.id.desc()).limit(30))).all()
        system_events = (await session.scalars(
            select(SystemEvent).order_by(SystemEvent.id.desc()).limit(50)
        )).all()
        paper_orders = (await session.scalars(
            select(PaperOrder).order_by(PaperOrder.created_at.desc()).limit(50)
        )).all()
        live_orders = (await session.scalars(
            select(LiveOrder).order_by(LiveOrder.created_at.desc()).limit(50)
        )).all()

    history = await app.portfolio.history()
    trades = await app.portfolio.trades()
    equity = [row["equity"] for row in history] or [float(app.settings.initial_capital)]
    audit = await app.auditor.audit(
        strategy_id="portfolio", metrics=compute_metrics(equity, trades),
        paper_days=_paper_days(status),
    )
    learning = await app.learner.current()

    return {
        "meta": {
            "ts": utcnow().isoformat(),
            "generated_by": "yandex-functions",
            "cycle": status.get("last_cycle", {}),
            "audit": audit,
        },
        "system/status": status,
        "system/mode": {
            "mode": await app.lifecycle.effective_mode(),
            "eligibility": eligibility,
            "live_learning_promotion": await app.lifecycle.live_learning_enabled(),
        },
        "system/health": health,
        "system/config": app.settings.public_dict(),
        "system/events": [_event(r.ts, r.level, r.event, r.message) for r in system_events],
        "portfolio": portfolio_state,
        "portfolio/balance": {
            "cash": portfolio_state["cash"], "equity": portfolio_state["total_equity"],
            "invested": portfolio_state["positions_value"], "currency": portfolio_state["currency"],
        },
        "portfolio/positions": portfolio_state["positions"],
        "portfolio/history": history,
        "portfolio/performance": compute_metrics(equity, trades),
        "portfolio/trades": trades,
        "markets": {
            "instruments": [{"symbol": k, "last": v} for k, v in prices.items()],
            "active_source": status["scanner"]["active_source"],
        },
        "markets/prices": prices,
        "markets/instruments": [{
            "id": r.id, "exchange": r.exchange, "symbol": r.symbol,
            "base": r.base, "quote": r.quote, "status": r.status,
            "min_order_size": r.min_order_size, "fee_pct": r.fee_pct,
        } for r in instruments],
        "markets/opportunities": status["scanner"]["last_results"],
        "markets/scanner": {
            "last_results": status["scanner"]["last_results"],
            "active_source": status["scanner"]["active_source"],
            "interval_seconds": app.settings.market_scan_interval_seconds,
        },
        "strategies": [{
            "id": r.id, "name": r.name, "family": r.family, "version": r.version,
            "description": r.description, "params": r.params,
            "status": r.status, "is_active": r.is_active,
        } for r in strategies],
        "strategies/results": [{
            "id": r.id, "strategy_id": r.strategy_id, "dataset": r.dataset,
            "metrics": r.metrics, "created_at": r.created_at.isoformat(),
        } for r in backtests],
        "strategies/active": [{
            "id": r.id, "status": r.status, "is_active": r.is_active,
        } for r in strategies if r.is_active],
        "risk/status": {
            "lifecycle": status["system"], "can_trade": app.lifecycle.can_trade,
            "equity": portfolio_state["total_equity"], "drawdown_pct": portfolio_state["drawdown_pct"],
            "eligibility": eligibility,
        },
        "risk/limits": app.risk.limits.as_dict(),
        "risk/events": [{
            "id": r.id, "ts": r.ts.isoformat(), "type": r.event_type,
            "decision": r.decision, "reason": r.reason, "details": r.details,
        } for r in risks],
        "trading/orders": [{
            "id": r.id, "symbol": r.instrument, "side": r.side, "amount": r.amount,
            "status": r.status, "filled_amount": r.filled_amount,
            "avg_fill_price": r.avg_fill_price, "fees": r.fees,
        } for r in paper_orders] + [{
            "id": r.id, "symbol": r.instrument, "side": r.side, "amount": r.amount,
            "status": r.status, "filled_amount": r.filled_amount,
            "avg_fill_price": r.avg_fill_price, "fees": r.fees,
        } for r in live_orders],
        "trading/history": trades,
        "trading/paper/status": {
            "mode": app.settings.trading_mode.value,
            "live_enabled": app.settings.is_live,
        },
        "news": [{
            "title": r.title, "source": r.source, "url": r.url,
            "relevance": r.relevance, "verified": r.verified,
            "injection_detected": bool((r.raw or {}).get("injection_detected")),
        } for r in news],
        "learning/status": {
            "status": learning.status, "mode": learning.mode,
            "lessons": len(learning.lessons), "params": learning.params,
            "live_applies": False,
        },
        "learning/report": learning.as_dict(),
        "learning/lessons": learning.lessons,
        "audit_logs": [{
            "ts": r.ts.isoformat(), "actor": r.actor,
            "action": r.action, "target": r.target, "outcome": r.outcome,
        } for r in (await _audit_logs())],
    }


async def _audit_logs() -> list[AuditLog]:
    async with session_scope() as session:
        return list((await session.scalars(
            select(AuditLog).order_by(AuditLog.id.desc()).limit(30)
        )).all())


def _event(ts: Any, level: str, event: str, message: str) -> dict[str, Any]:
    return {
        "ts": ts.isoformat() if hasattr(ts, "isoformat") else str(ts),
        "level": level, "event": event, "message": message,
    }


def _paper_days(status: dict[str, Any]) -> int:
    system = status.get("system", {})
    eligibility = system.get("live_eligibility") or {}
    return int(eligibility.get("paper_days_completed", 0) or 0)


async def publish_trade_events(d1: D1Client) -> int:
    """Write fills/closes to D1 so the Telegram Worker can notify the owner."""
    async with session_scope() as session:
        orders = (await session.scalars(
            select(PaperOrder).order_by(PaperOrder.created_at.desc()).limit(20)
        )).all()
        trades = (await session.scalars(
            select(Trade).where(Trade.closed_at.is_not(None))
            .order_by(Trade.created_at.desc()).limit(20)
        )).all()
    rows: list[list[Any]] = []
    for order in orders:
        if order.filled_amount <= 0:
            continue
        rows.append([
            f"order:{order.id}:{order.status}:{order.filled_amount}", utcnow().isoformat(),
            str(order.side).upper(), order.instrument, order.filled_amount,
            order.avg_fill_price, order.fees,
            None, json.dumps({"status": order.status, "order_id": order.id}),
        ])
    for trade in trades:
        rows.append([
            f"trade:{trade.id}:closed", utcnow().isoformat(), "CLOSE", trade.instrument,
            trade.amount, trade.exit_price or 0, trade.exit_fee, trade.pnl,
            json.dumps({
                "entry_price": trade.entry_price, "exit_price": trade.exit_price,
                "pnl_pct": trade.pnl_pct, "entry_fee": trade.entry_fee,
                "exit_fee": trade.exit_fee,
            }),
        ])
    published = 0
    for row in rows:
        await d1.query(
            "INSERT OR IGNORE INTO trade_events "
            "(dedupe_key, ts, kind, symbol, amount, price, fee, pnl, payload) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", row,
        )
        published += 1
    return published


async def run_once() -> dict[str, Any]:
    settings = get_settings()
    app = ProfitRaApplication(settings)
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    init_engine(settings.database_url)
    await create_tables()
    await app.initialize()
    d1 = D1Client.from_env()
    commands: list[dict[str, Any]] = []
    published = False
    try:
        await prune_old_candles(days=14)
        if d1:
            commands = await process_commands(app, d1)
        cycle = await app.cycle()
        state = await build_state(app)
        state["meta"]["commands"] = commands
        if d1:
            await d1.query(
                "INSERT INTO bot_state (ts, payload) VALUES (?, ?)",
                [datetime.now(UTC).isoformat(), json.dumps(state, default=str)],
            )
            published = True
            await publish_trade_events(d1)
        return {
            "cycle": cycle, "commands": commands,
            "published": published, "ts": state["meta"]["ts"],
        }
    finally:
        await app.data.close()
        if d1:
            await d1.close()


async def _main() -> None:
    result = await run_once()
    print(json.dumps(result, default=str, ensure_ascii=False))


if __name__ == "__main__":  # pragma: no cover - entry point for GitHub Actions
    asyncio.run(_main())
