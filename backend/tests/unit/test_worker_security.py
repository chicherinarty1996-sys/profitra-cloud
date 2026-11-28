"""Focused worker security tests. Stubs only: no Cloudflare or Telegram calls."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest

CLOUD_DIR = Path(__file__).resolve().parents[3] / "cloud" / "cloudflare"


class _Response:
    def __init__(self, body="", status=200, headers=None):
        self.body = body
        self.status = status
        self.headers = headers or {}

    @classmethod
    def json(cls, body, *, status=200, headers=None):
        return cls(json.dumps(body), status=status, headers=headers)


class _Entrypoint:
    def __init__(self, env=None, **_kwargs):
        self.env = env


if "workers" not in sys.modules:
    _workers = ModuleType("workers")
    _workers.Response = _Response
    _workers.WorkerEntrypoint = _Entrypoint
    _workers.fetch = AsyncMock()
    sys.modules["workers"] = _workers

sys.path.insert(0, str(CLOUD_DIR))
import bot_worker  # noqa: E402


class _Run:
    def __init__(self, results=None, meta=None):
        self.results = results or []
        self.meta = meta


class _Statement:
    def __init__(self, db, sql):
        self.db = db
        self.sql = sql
        self.params: tuple = ()

    def bind(self, *params):
        self.params = params
        return self

    async def run(self):
        return await self.db.run(self.sql, self.params)


class FakeDB:
    """Minimal in-memory D1 stand-in."""

    def __init__(self, state=None, pending=None):
        self.state = state or {}
        self.pending = dict(pending or {})
        self.commands: list[dict] = []
        self.updates: set[str] = set()

    def prepare(self, sql):
        return _Statement(self, sql)

    async def run(self, sql, params=()):
        if sql.startswith("SELECT payload FROM bot_state"):
            payload = json.dumps(self.state) if self.state else None
            return _Run([SimpleNamespace(payload=payload)] if payload else [])
        if sql.startswith("SELECT action, payload, created_at FROM pending_actions"):
            row = self.pending.get(params[0])
            return _Run([SimpleNamespace(**row)] if row else [])
        if sql.startswith("DELETE FROM pending_actions"):
            self.pending.pop(params[0], None)
            return _Run()
        if sql.startswith("INSERT INTO pending_actions"):
            self.pending[params[0]] = {
                "action": params[1], "payload": params[2], "created_at": params[3],
            }
            return _Run(meta=SimpleNamespace(changes=1))
        if sql.startswith("INSERT OR IGNORE INTO telegram_updates"):
            inserted = params[0] not in self.updates
            if inserted:
                self.updates.add(params[0])
            return _Run(meta=SimpleNamespace(changes=1 if inserted else 0))
        if sql.startswith("INSERT INTO commands"):
            self.commands.append({
                "command": params[0], "args": params[1], "user_id": params[2],
                "status": "PENDING", "created_at": params[3],
            })
            return _Run(meta=SimpleNamespace(changes=1))
        return _Run()


class _Request:
    def __init__(self, url, method="GET", headers=None, body=""):
        self.url = url
        self.method = method
        self.headers = headers or {}
        self._body = body if isinstance(body, str) else json.dumps(body)

    async def text(self):
        return self._body


def _env(db, **overrides):
    values = {
        "DB": db,
        "WEBHOOK_SECRET": "hook-secret",
        "READ_TOKEN": "read-token",
        "CONTROL_TOKEN": "control-token",
        "TELEGRAM_BOT_TOKEN": "bot-token",
        "ALLOWED_USER_IDS": "123",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _healthy_state():
    return {
        "meta": {"ts": datetime.now(UTC).isoformat(), "cycle": {}},
        "system/mode": {"eligibility": {"eligible": True}},
        "system/status": {"system": {"status": "RUNNING"}},
    }


async def test_empty_secrets_reject_every_request():
    worker = bot_worker.Default(_env(FakeDB(), WEBHOOK_SECRET="", READ_TOKEN=""))
    webhook = _Request(
        "https://example.test/telegram/",
        body=json.dumps({"update_id": 1, "message": {"text": "/pause"}}),
        headers={"x-profitra-token": ""},
    )
    assert (await worker.fetch(webhook)).status == 401
    cron = _Request("https://example.test/cron", headers={"x-profitra-token": ""})
    assert (await worker.fetch(cron)).status == 401
    api = _Request("https://example.test/api/state", headers={"x-profitra-token": ""})
    assert (await worker.fetch(api)).status == 401


async def test_telegram_secret_token_header_is_enforced(monkeypatch):
    monkeypatch.setattr(bot_worker, "_post", AsyncMock())
    db = FakeDB()
    worker = bot_worker.Default(_env(db, TELEGRAM_WEBHOOK_SECRET_TOKEN="tg-secret"))
    request = _Request("https://example.test/telegram/hook-secret", body="{}")
    assert (await worker._telegram(request, "hook-secret")).status == 401
    good = _Request(
        "https://example.test/telegram/hook-secret",
        body="{}",
        headers={"x-telegram-bot-api-secret-token": "tg-secret"},
    )
    assert (await worker._telegram(good, "hook-secret")).status == 200


@pytest.mark.parametrize("data", ["mode:paper", "mode:live", "learning:promote"])
async def test_non_owner_callback_is_never_queued(monkeypatch, data):
    posts = AsyncMock()
    monkeypatch.setattr(bot_worker, "_post", posts)
    db = FakeDB(_healthy_state())
    worker = bot_worker.Default(_env(db))
    update = {
        "update_id": 1,
        "callback_query": {
            "id": "cb1",
            "from": {"id": 999},
            "message": {"chat": {"id": 999}},
            "data": data,
        },
    }
    request = _Request("https://example.test/telegram/hook-secret", body=update)
    assert (await worker._telegram(request, "hook-secret")).status == 200
    assert db.commands == []
    reply = posts.await_args_list[-1].args[2]["text"]
    assert "Доступ только" in reply


async def test_duplicate_update_is_not_processed(monkeypatch):
    posts = AsyncMock()
    monkeypatch.setattr(bot_worker, "_post", posts)
    db = FakeDB(_healthy_state())
    worker = bot_worker.Default(_env(db))
    update = {"update_id": 42, "message": {"chat": {"id": 123}, "from": {"id": 123}, "text": "/pause"}}
    request = _Request("https://example.test/telegram/hook-secret", body=update)
    assert (await worker._telegram(request, "hook-secret")).status == 200
    assert [row["command"] for row in db.commands] == ["pause"]
    assert (await worker._telegram(request, "hook-secret")).body == json.dumps(
        {"ok": True, "duplicate": True}
    )
    assert len(db.commands) == 1
    assert posts.await_count == 1


async def test_stale_pending_is_ignored_and_cleared():
    stale = (datetime.now(UTC) - timedelta(minutes=20)).isoformat()
    db = FakeDB(pending={"123": {"action": "sell", "payload": "{}", "created_at": stale}})
    worker = bot_worker.Default(_env(db))
    assert await worker._get_pending(123) is None
    assert db.pending == {}
    await worker._set_pending(123, "sell", "{}")
    assert (await worker._get_pending(123))["action"] == "sell"


async def test_post_command_queues_row():
    db = FakeDB(_healthy_state())
    worker = bot_worker.Default(_env(db))
    request = _Request(
        "https://example.test/api/system/pause",
        method="POST",
        headers={
            "x-profitra-token": "read-token",
            "x-profitra-control-token": "control-token",
        },
        body={"reason": "maintenance"},
    )
    response = await worker._api(request, "system/pause")
    assert response.status == 200
    assert json.loads(response.body) == {"queued": "pause", "status": "PENDING"}
    assert len(db.commands) == 1
    row = db.commands[0]
    assert row["command"] == "pause"
    assert row["args"] == "maintenance"
    assert row["status"] == "PENDING"
    assert row["created_at"]


async def test_post_commands_require_control_token():
    db = FakeDB(_healthy_state())
    worker = bot_worker.Default(_env(db))
    request = _Request(
        "https://example.test/api/system/pause",
        method="POST",
        headers={"x-profitra-token": "read-token"},
        body={"reason": "maintenance"},
    )
    assert (await worker._api(request, "system/pause")).status == 401
    assert db.commands == []


async def test_post_mode_and_reset_stop_are_validated():
    db = FakeDB(_healthy_state())
    worker = bot_worker.Default(_env(db))
    headers = {
        "x-profitra-token": "read-token",
        "x-profitra-control-token": "control-token",
    }

    bad_mode = _Request(
        "https://example.test/api/system/mode", method="POST",
        headers=headers, body={"reason": "UNKNOWN"},
    )
    assert (await worker._api(bad_mode, "system/mode")).status == 400
    mode = _Request(
        "https://example.test/api/system/mode", method="POST",
        headers=headers, body={"reason": "LIVE"},
    )
    assert json.loads((await worker._api(mode, "system/mode")).body)["queued"] == "mode_live"
    assert db.commands[-1]["user_id"] == "123"  # attributed to the configured owner

    bad_reset = _Request(
        "https://example.test/api/system/reset-stop", method="POST",
        headers=headers, body={"reason": "just do it"},
    )
    assert (await worker._api(bad_reset, "system/reset-stop")).status == 400
    reset = _Request(
        "https://example.test/api/system/reset-stop", method="POST",
        headers=headers, body={"reason": "owner confirmed"},
    )
    assert json.loads((await worker._api(reset, "system/reset-stop")).body)["queued"] == "reset_stop"
    assert [row["command"] for row in db.commands] == ["mode_live", "reset_stop"]

    unknown = _Request("https://example.test/api/nope", method="POST", headers=headers, body="{}")
    assert (await worker._api(unknown, "nope")).status == 404


async def test_health_reports_stale_snapshot():
    old = (datetime.now(UTC) - timedelta(minutes=25)).isoformat()
    worker = bot_worker.Default(_env(FakeDB({"meta": {"ts": old, "cycle": {}}})))
    request = _Request("https://example.test/api/health", headers={"x-profitra-token": "read-token"})
    body = json.loads((await worker._api(request, "health")).body)
    assert body["healthy"] is True
    assert body["meta"]["stale"] is True
