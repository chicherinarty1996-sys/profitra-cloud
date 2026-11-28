"""API control hardening: bound approvals, audited controls, sanitised health."""

from __future__ import annotations

from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from profitra.api import auth as auth_module
from profitra.api.app import create_app
from profitra.application import ProfitRaApplication
from profitra.db.base import session_scope
from profitra.db.models import AuditLog, SystemState

APPROVAL_PHRASE = "I ACCEPT THE RISK OF LIVE TRADING"


def auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-api-token"}


@pytest.fixture
async def api(isolated_database, bus):
    application = ProfitRaApplication(isolated_database, bus)
    application._safe_cycle = AsyncMock()  # type: ignore[method-assign]
    application.scanner.scan = AsyncMock(return_value=[])  # type: ignore[method-assign]
    fastapi_app = create_app(application, isolated_database)
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield SimpleNamespace(client=client, app=fastapi_app, application=application, settings=isolated_database)


@pytest.fixture
def clean_limits():
    auth_module._requests.clear()
    yield
    auth_module._requests.clear()


async def _audits(action: str) -> list[tuple[str, dict, str]]:
    async with session_scope() as session:
        rows = (await session.scalars(
            select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id.asc())
        )).all()
    return [(r.actor, r.after, r.outcome) for r in rows]


async def _approved() -> bool:
    async with session_scope() as session:
        state = await session.get(SystemState, 1)
    return bool(state and state.live_approved_by_user)


async def test_live_approval_rejects_untrusted_user_id(api):
    response = await api.client.post("/api/system/live-approval", headers=auth_headers(), json={
        "user_id": 999, "confirm_phrase": APPROVAL_PHRASE,
    })
    assert response.status_code == 403
    assert await _approved() is False
    audits = await _audits("API_LIVE_APPROVAL")
    assert audits and audits[-1][2] == "DENIED"
    assert audits[-1][0].startswith("api:")


async def test_live_approval_binds_to_configured_owner(api, isolated_database):
    # Legacy clients may omit user_id: the sole allow-listed owner is used.
    response = await api.client.post("/api/system/live-approval", headers=auth_headers(), json={
        "confirm_phrase": APPROVAL_PHRASE,
    })
    assert response.status_code == 200
    assert await _approved() is True
    audits = await _audits("API_LIVE_APPROVAL")
    assert audits[-1][1]["owner_id"] == 12345
    assert audits[-1][0].startswith("api:")


async def test_live_approval_fails_closed_without_owner_allow_list(api, isolated_database, monkeypatch):
    monkeypatch.setattr(isolated_database, "telegram_allowed_user_ids", "")
    response = await api.client.post("/api/system/live-approval", headers=auth_headers(), json={
        "user_id": 12345, "confirm_phrase": APPROVAL_PHRASE,
    })
    assert response.status_code == 403
    assert await _approved() is False
    assert await _audits("API_LIVE_APPROVAL") == [] or (await _audits("API_LIVE_APPROVAL"))[-1][2] == "DENIED"


async def test_public_health_does_not_leak_component_details(api, monkeypatch):
    async def fake_health() -> dict:
        return {
            "healthy": False,
            "status": "DEGRADED",
            "components": [{
                "name": "database", "healthy": False,
                "detail": "SECRET-EXCEPTION-DETAIL", "critical": True,
            }],
        }

    monkeypatch.setattr(api.application, "health", fake_health)
    response = await api.client.get("/api/system/health")
    assert response.status_code == 200
    assert "SECRET-EXCEPTION-DETAIL" not in response.text
    assert response.json() == {
        "healthy": False, "status": "DEGRADED",
        "components": [{"name": "database", "healthy": False}],
    }


async def test_public_health_does_not_leak_real_exception_text(api):
    async def broken_check() -> None:
        raise RuntimeError("super-secret-backend-detail")

    api.application.lifecycle.register("broken", broken_check)  # type: ignore[arg-type]
    response = await api.client.get("/api/system/health")
    assert response.status_code == 200
    assert "super-secret-backend-detail" not in response.text
    assert response.json()["components"][0] == {"name": "broken", "healthy": False}


async def test_state_changing_controls_are_audited(api):
    api.application.cycle = AsyncMock(return_value={"opportunities": 0, "submitted": 0})  # type: ignore[method-assign]
    controls = [
        ("/api/system/pause", {"reason": "audit check"}, "API_SYSTEM_PAUSED"),
        ("/api/system/resume", {}, "API_SYSTEM_RESUMED"),
        ("/api/system/stop", {"reason": "audit check"}, "API_EMERGENCY_STOP"),
        ("/api/system/reset-stop", {"reason": "owner confirmed"}, "API_EMERGENCY_STOP_RESET"),
        ("/api/system/mode", {"reason": "PAPER"}, "API_TRADING_MODE_CHANGE"),
        ("/api/system/cycle", {}, "API_CYCLE_TRIGGERED"),
    ]
    for path, body, action in controls:
        response = await api.client.post(path, headers=auth_headers(), json=body)
        assert response.status_code == 200, f"{path}: {response.text}"
        audits = await _audits(action)
        assert audits, f"missing audit entry for {action}"
        assert audits[-1][0].startswith("api:")


async def test_rate_limit_counts_only_verified_tokens(api, isolated_database, monkeypatch, clean_limits):
    monkeypatch.setattr(isolated_database, "api_rate_limit_per_minute", 2)
    for _ in range(2):
        assert (await api.client.get("/api/system/config", headers=auth_headers())).status_code == 200
    assert (await api.client.get("/api/system/config", headers=auth_headers())).status_code == 429

    bad = {"Authorization": "Bearer definitely-wrong"}
    for _ in range(3):
        assert (await api.client.get("/api/system/config", headers=bad)).status_code == 401

    # A different token fingerprint gets its own window.
    monkeypatch.setattr(isolated_database, "api_token", "second-valid-token")
    other = {"Authorization": "Bearer second-valid-token"}
    assert (await api.client.get("/api/system/config", headers=other)).status_code == 200
    assert all(window for window in auth_module._requests.values())


def test_empty_rate_limit_windows_are_pruned(clean_limits):
    auth_module._requests["expired:key"] = deque([0.0])
    auth_module._prune_stale(61.0)
    assert "expired:key" not in auth_module._requests
