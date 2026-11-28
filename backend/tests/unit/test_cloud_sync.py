"""Cloud runner: D1 REST client, queued commands and bot command formatting."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx

from profitra.cloud_sync import D1Client, process_commands, publish_trade_events
from profitra.core.errors import LiveTradingNotAllowedError
from profitra.db.base import session_scope
from profitra.db.models import PaperOrder

CLOUD_DIR = Path(__file__).resolve().parents[3] / "cloud" / "cloudflare"
sys.path.insert(0, str(CLOUD_DIR))
import formatting  # noqa: E402


def test_d1_client_from_env_returns_none_without_credentials(monkeypatch):
    for key in ("PROFITRA_CF_ACCOUNT_ID", "PROFITRA_CF_D1_ID", "PROFITRA_CF_API_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    assert D1Client.from_env() is None


async def test_d1_client_queries_and_returns_results():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer secret"
        body = json.loads(request.content)
        assert body["sql"] == "SELECT ?"
        assert body["params"] == [42]
        return httpx.Response(200, json={
            "success": True,
            "result": [{"results": [{"answer": "42"}], "success": True}],
        })

    transport = httpx.MockTransport(handler)
    client = D1Client("acc", "db", "secret", httpx.AsyncClient(transport=transport))
    assert await client.query("SELECT ?", [42]) == [{"answer": "42"}]


async def test_queued_commands_are_applied_and_marked_done(isolated_database):
    rows = [
        {"id": 1, "command": "pause", "args": "maintenance",
         "user_id": "12345", "status": "PENDING"},
        {"id": 2, "command": "unknown", "args": "", "user_id": "", "status": "PENDING"},
    ]
    updates: list[list[object]] = []

    class FakeD1:
        async def query(self, sql, params=None):
            if sql.startswith("SELECT"):
                return rows
            if "RETURNING" in sql:
                return [{"id": params[0]}]
            updates.append(params or [])
            return []

    lifecycle = SimpleNamespace(
        pause=AsyncMock(), resume=AsyncMock(), emergency_stop=AsyncMock(),
        reset_emergency_stop=AsyncMock(), can_trade=True,
    )
    scanner = SimpleNamespace(scan=AsyncMock())
    app = SimpleNamespace(
        lifecycle=lifecycle, scanner=scanner, cycle=AsyncMock(), settings=isolated_database
    )

    result = await process_commands(app, FakeD1())  # type: ignore[arg-type]
    assert result == [
        {"command": "pause", "result": "OK"},
        {"command": "unknown", "result": "UNKNOWN_COMMAND"},
    ]
    lifecycle.pause.assert_awaited_once_with("maintenance")
    assert len([u for u in updates if len(u) == 4]) == 2


async def test_privileged_command_requires_allowlisted_owner(isolated_database):
    rows = [
        {"id": 3, "command": "stop", "args": "intrusion",
         "user_id": "999", "status": "PENDING"},
    ]

    class FakeD1:
        async def query(self, sql, params=None):
            if sql.startswith("SELECT"):
                return rows
            if "RETURNING" in sql:
                return [{"id": params[0]}]
            return []

    lifecycle = SimpleNamespace(emergency_stop=AsyncMock())
    app = SimpleNamespace(lifecycle=lifecycle, settings=isolated_database)

    result = await process_commands(app, FakeD1())  # type: ignore[arg-type]
    assert result == [{"command": "stop", "result": "UNAUTHORIZED"}]
    lifecycle.emergency_stop.assert_not_awaited()


async def test_blocked_mode_switch_reports_real_reason(isolated_database):
    rows = [
        {"id": 4, "command": "mode_live", "args": "",
         "user_id": "12345", "status": "PENDING"},
    ]

    class FakeD1:
        async def query(self, sql, params=None):
            if sql.startswith("SELECT"):
                return rows
            if "RETURNING" in sql:
                return [{"id": params[0]}]
            return []

    lifecycle = SimpleNamespace(
        request_mode=AsyncMock(side_effect=LiveTradingNotAllowedError("gates closed"))
    )
    app = SimpleNamespace(lifecycle=lifecycle, settings=isolated_database)

    result = await process_commands(app, FakeD1())  # type: ignore[arg-type]
    assert result == [{"command": "mode_live", "result": "BLOCKED: gates closed"}]


def test_bot_formatting_respects_owner_allow_list():
    payload = {
        "system/status": {"system": {"status": "RUNNING", "trading_mode": "PAPER"},
                          "scanner": {"active_source": "bybit"}},
        "portfolio": {"total_equity": 1000, "currency": "USD", "cash": 900,
                      "positions_value": 100, "realized_pnl": 0, "unrealized_pnl": 0,
                      "positions": [{"id": "p1", "symbol": "BTC/USDT", "amount": 0.01,
                                     "entry_price": 100, "mark": 101, "unrealized_pnl": 0.01}]},
        "markets/prices": {"BTC/USDT": 50000},
        "market/opportunities": [],
    }
    denied, cmd, _ = formatting.handle_command("/stop", payload, allowed=False)
    assert "владельца" in denied.lower() and cmd is None

    answer, cmd, _ = formatting.handle_command("/stop", payload, allowed=True)
    assert "Аварийная остановка" in answer and cmd == "stop"

    answer, cmd, sell_kb = formatting.handle_command("/portfolio", payload, allowed=True)
    assert "BTC/USDT" in answer
    assert sell_kb["inline_keyboard"][0][0]["callback_data"] == "sell:p1"

    answer, cmd, keyboard = formatting.handle_command("/status", payload, allowed=True)
    assert "Работает" in answer and "1 000.00" in answer.replace(",", "") and cmd is None
    assert keyboard is None

    answer, _, kb = formatting.handle_command("/mode", payload, allowed=True)
    assert "виртуальные деньги" in answer.lower()
    buttons = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
    assert "menu:/learning" in buttons and "learning:promote" not in buttons

    payload["system/mode"] = {"mode": "PAPER", "eligibility": {"eligible": False, "paper_days_completed": 1},
                              "live_learning_promotion": False}
    answer, _, kb = formatting.handle_command("/learning", payload, allowed=True)
    assert "из paper" in answer.lower()
    assert kb and kb["inline_keyboard"][0][0]["callback_data"] == "learning:promote"
    assert all(
        b["callback_data"] != "mode:paper"
        for row in kb["inline_keyboard"] for b in row
    )

    kb_bottom = formatting.bottom_keyboard()
    assert kb_bottom["persistent"] is True
    assert sum(len(row) for row in kb_bottom["keyboard"]) == len(formatting.BOTTOM_LABELS)
    assert formatting.command_from_text("📊 Статус") == "/status"
    assert formatting.command_from_text("🔁 Режим") == "/mode"

    import re

    for command in ("/start", "/help", "/mode", "/status", "/balance", "/portfolio",
                    "/learning"):
        text, _, _ = formatting.handle_command(command, payload, allowed=True)
        bad = [m.group(0) for m in re.finditer(r"<(?!/?b>)[^>]+>", text)]
        assert not bad, f"{command} contains invalid Telegram HTML: {bad}"

    reply, cmd, _ = formatting.handle_command("/markets", payload, allowed=True)
    assert cmd is None and reply


async def test_trade_events_keep_original_order_side(isolated_database):
    async with session_scope() as session:
        session.add(PaperOrder(
            id="sell-1", intent_id="sell-1", instrument="BTC/USDT", side="SELL",
            order_type="MARKET", amount=0.1, price=100.0, status="FILLED",
            filled_amount=0.1, avg_fill_price=99.0, fees=0.1,
        ))

    inserts: list[list[object]] = []

    class FakeD1:
        async def query(self, sql, params=None):
            if sql.startswith("INSERT"):
                inserts.append(list(params or []))
            return []

    await publish_trade_events(FakeD1())  # type: ignore[arg-type]
    assert any(row[2] == "SELL" for row in inserts)
    assert not any(row[2] == "BUY" for row in inserts)
    report = formatting.format_trade_event({"kind": "SELL", "symbol": "BTC/USDT",
                                            "amount": 0.1, "price": 99, "fee": 0.1})
    assert "Продажа" in report and "Покупка" not in report


def test_format_trade_event_close_report():
    report = formatting.format_trade_event({
        "kind": "CLOSE", "symbol": "BTC/USDT", "amount": 0.01,
        "price": 61000, "fee": 0.2, "pnl": 12.5,
        "payload": json.dumps({"entry_price": 60000, "pnl_pct": 2.1}),
    })
    assert "Продажа" in report and "+12.50" in report and "61 000" in report
