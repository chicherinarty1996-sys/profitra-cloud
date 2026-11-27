"""Persistence, repositories, state and backups."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from profitra.core.errors import ProfitRaError
from profitra.db.backup import BackupManager
from profitra.db.base import session_scope
from profitra.db.models import MarketCandle, SystemState
from profitra.db.repositories import MarketRepository, SettingsRepository, StateRepository
from tests.conftest import make_candles


async def test_instruments_candles_and_snapshots_roundtrip():
    async with session_scope() as session:
        repo = MarketRepository(session)
        instrument = await repo.upsert_instrument({
            "exchange": "bybit", "symbol": "BTC/USDT", "base": "BTC", "quote": "USDT",
        })
        assert instrument.id is not None
        candles = make_candles(30)
        added = await repo.save_candles("BTC/USDT", 60, [c.as_dict() for c in candles])
        assert added == 30
        again = await repo.save_candles("BTC/USDT", 60, [c.as_dict() for c in candles])
        assert again == 0  # idempotent
        loaded = await repo.candles("BTC/USDT", 60)
        assert len(loaded) == 30
    async with session_scope() as session:
        rows = (await session.scalars(select(MarketCandle))).all()
        assert len(rows) == 30


async def test_system_state_singleton():
    async with session_scope() as session:
        repo = StateRepository(session)
        state = await repo.get()
        state.pause_reason = "test"
    async with session_scope() as session:
        state = await StateRepository(session).get()
        assert state.pause_reason == "test"
        assert (await session.scalar(select(SystemState.id))) == 1


async def test_protected_settings_cannot_be_overwritten():
    async with session_scope() as session:
        repo = SettingsRepository(session)
        await repo.set("protected.key", "original", protected=True)
        with pytest.raises(ProfitRaError):
            await repo.set("protected.key", "tampered")


async def test_sqlite_backup_and_restore(isolated_database, tmp_path):
    async with session_scope() as session:
        await SettingsRepository(session).set("check", {"nested": "value"})
    manager = BackupManager(isolated_database)
    manager.settings = isolated_database.model_copy(update={"backup_dir": tmp_path / "backups"})
    result = await manager.backup()
    assert result.path.exists()
    assert result.sha256 and result.size_bytes > 0
    async with session_scope() as session:
        await SettingsRepository(session).set("check", "changed")
    await manager.restore(result.path, confirm=True)
    async with session_scope() as session:
        assert await SettingsRepository(session).get("check") == {"nested": "value"}
