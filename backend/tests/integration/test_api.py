"""API authentication, read/write endpoints and absence of secret leakage."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from profitra.api.app import create_app
from profitra.application import ProfitRaApplication
from tests.conftest import make_candles


@pytest.fixture
def client(isolated_database, bus):
    app = ProfitRaApplication(isolated_database, bus)
    # Prevent scheduled/network work during HTTP tests.
    app._safe_cycle = AsyncMock()  # type: ignore[method-assign]
    app.scanner.scan = AsyncMock(return_value=[])  # type: ignore[method-assign]
    with TestClient(create_app(app, isolated_database), raise_server_exceptions=False) as test_client:
        yield test_client


def auth(client):
    return {"Authorization": "Bearer test-api-token"}


def test_unauthenticated_requests_rejected(client):
    assert client.get("/api/system/status").status_code == 401
    assert client.get("/api/portfolio").status_code == 401
    assert client.post("/api/system/pause", json={}).status_code == 401


def test_health_is_public(client):
    response = client.get("/api/system/health")
    assert response.status_code == 200
    assert "healthy" in response.json()


def test_read_endpoints(client):
    for path in [
        "/api/system/status", "/api/portfolio", "/api/portfolio/balance",
        "/api/portfolio/positions", "/api/portfolio/history", "/api/portfolio/performance",
        "/api/portfolio/trades", "/api/markets", "/api/markets/prices",
        "/api/markets/instruments", "/api/markets/opportunities", "/api/markets/scanner",
        "/api/strategies", "/api/strategies/results", "/api/strategies/active",
        "/api/risk/status", "/api/risk/limits", "/api/risk/events",
        "/api/trading/orders", "/api/trading/history", "/api/trading/paper/status",
        "/api/ai/activity", "/api/ai/decisions", "/api/news", "/api/system/config",
        "/api/system/events",
    ]:
        response = client.get(path, headers=auth(client))
        assert response.status_code == 200, f"{path}: {response.text[:200]}"


def test_control_endpoints_and_emergency_stop(client):
    assert client.post("/api/system/pause", json={"reason": "test"}, headers=auth(client)).status_code == 200
    assert client.post("/api/system/resume", headers=auth(client)).status_code == 200
    response = client.post("/api/system/stop", json={"reason": "incident"}, headers=auth(client))
    assert response.status_code == 200
    assert response.json()["status"] == "EMERGENCY_STOPPED"


def test_live_approval_requires_exact_phrase(client):
    response = client.post("/api/system/live-approval",
                           json={"user_id": 12345, "confirm_phrase": "maybe"},
                           headers=auth(client))
    assert response.status_code == 400


def test_backtest_endpoint_uses_real_data(client, monkeypatch):
    app = client.app.state.profitra
    candles = make_candles(120)

    async def fake_candles(symbol, interval=60, limit=200):
        return candles

    monkeypatch.setattr(app.data, "get_candles", fake_candles)
    body = {"strategy_id": "trend_following", "symbol": "XBT/USD", "limit": 120}
    response = client.post("/api/strategies/backtest", json=body, headers=auth(client))
    assert response.status_code == 200
    data = response.json()
    assert data["bars"] == 120
    assert "metrics" in data
    assert client.get("/api/strategies/results", headers=auth(client)).json()


def test_strategy_admission_requires_explicit_owner_confirmation(client):
    body = {"status": "ADMITTED", "confirm_phrase": "wrong"}
    assert client.post("/api/strategies/trend_following/status", json=body,
                       headers=auth(client)).status_code == 400

    body["confirm_phrase"] = "OWNER APPROVES STRATEGY STATUS CHANGE"
    # Cannot jump straight to ADMITTED — PAPER period is required.
    assert client.post("/api/strategies/trend_following/status", json=body,
                       headers=auth(client)).status_code == 400

    body["status"] = "PAPER"
    response = client.post("/api/strategies/trend_following/status", json=body, headers=auth(client))
    assert response.status_code == 200
    assert response.json()["status"] == "PAPER"


def test_public_config_contains_no_secrets(client):
    data = client.get("/api/system/config", headers=auth(client)).json()
    assert "api_token" not in data
    assert "groq_api_key" not in data
    assert data["risk_limits"]["risk_per_trade_pct"] == 1.0
