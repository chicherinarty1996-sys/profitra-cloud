"""Strategy catalogue and admission state (persisted in the database)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from profitra.db.base import session_scope
from profitra.db.models import Strategy as StrategyRow
from profitra.strategies.base import Strategy
from profitra.strategies.implementations import STRATEGY_CLASSES

# Promotion is a controlled process, never a side effect of a good backtest.
STATUS_ORDER = ("RESEARCH", "BACKTESTED", "PAPER", "ADMITTED", "REJECTED")


class StrategyRegistry:
    def __init__(self) -> None:
        self._strategies: dict[str, Strategy] = {}
        for cls in STRATEGY_CLASSES:
            instance = cls()
            self._strategies[instance.id] = instance

    def get(self, strategy_id: str) -> Strategy | None:
        return self._strategies.get(strategy_id)

    def all(self) -> list[Strategy]:
        return list(self._strategies.values())

    async def sync_to_database(self) -> None:
        async with session_scope() as session:
            for strategy in self._strategies.values():
                row = await session.get(StrategyRow, strategy.id)
                if row is None:
                    session.add(StrategyRow(
                        id=strategy.id, name=strategy.name, family=strategy.family,
                        description=strategy.description, version=strategy.version,
                        params=strategy.params, status="RESEARCH", is_active=False,
                    ))
                else:
                    row.name = strategy.name
                    row.version = strategy.version
                    row.description = strategy.description

    async def states(self) -> dict[str, dict[str, Any]]:
        async with session_scope() as session:
            rows = (await session.scalars(select(StrategyRow))).all()
            return {
                row.id: {
                    "status": row.status, "is_active": row.is_active,
                    "version": row.version, "params": row.params,
                }
                for row in rows
            }

    async def set_status(self, strategy_id: str, status: str, *, is_active: bool | None = None) -> None:
        if status not in STATUS_ORDER:
            raise ValueError(f"unknown strategy status: {status}")
        async with session_scope() as session:
            row = await session.get(StrategyRow, strategy_id)
            if row is None:
                raise KeyError(strategy_id)
            row.status = status
            if is_active is not None:
                row.is_active = is_active
