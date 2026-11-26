"""Unit checks for the RF-region Bybit relay deployed to Yandex Functions."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import httpx

MODULE_PATH = (
    Path(__file__).resolve().parents[3]
    / "cloud" / "yandex" / "bybit_bridge" / "handler.py"
)


def _load(monkeypatch, token: str | None = None):
    monkeypatch.setenv("BRIDGE_TOKEN", token or "bridge-token")
    spec = importlib.util.spec_from_file_location("yandex_bridge_handler", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _event(payload: dict) -> dict:
    return {"body": json.dumps(payload), "isBase64Encoded": False}


async def test_bridge_rejects_bad_token(monkeypatch):
    handler = _load(monkeypatch).handler
    result = await handler(_event({"token": "wrong"}), None)
    assert result["statusCode"] == 401


async def test_bridge_rejects_non_bybit_target(monkeypatch):
    handler = _load(monkeypatch).handler
    result = await handler(_event({
        "token": "bridge-token",
        "method": "GET",
        "url": "https://api.binance.com/api/v3/time",
    }), None)
    assert result["statusCode"] == 403


async def test_bridge_forwards_to_bybit(monkeypatch):
    module = _load(monkeypatch)
    seen: list[httpx.Request] = []

    def transport(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={
            "retCode": 0,
            "result": {"timeNano": "1795719449000000000"},
        })

    original_client = module.httpx.AsyncClient
    monkeypatch.setattr(
        module.httpx, "AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(transport)),
    )
    result = await module.handler(_event({
        "token": "bridge-token",
        "method": "GET",
        "url": "https://api.bybit.com/v5/market/time",
        "headers": {"x-bapi-api-key": "key", "host": "evil.example"},
        "body": None,
    }), None)
    assert result["statusCode"] == 200
    assert len(seen) == 1
    assert seen[0].url.host == "api.bybit.com"
    assert seen[0].headers.get("x-bapi-api-key") == "key"
    assert seen[0].headers.get("host") == "api.bybit.com"
    inner = json.loads(result["body"])
    assert inner["status_code"] == 200
    assert json.loads(inner["text"])["retCode"] == 0
