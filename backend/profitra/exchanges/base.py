"""Exchange adapter contract. Private adapters are only usable in explicitly approved LIVE mode."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ExchangeAdapter(Protocol):
    name: str

    async def place_order(
        self, *, symbol: str, side: str, amount: float, reference_price: float,
        idempotency_key: str,
    ) -> dict[str, Any]: ...

    async def query_order(self, *, idempotency_key: str) -> dict[str, Any] | None: ...

    async def cancel_order(self, *, exchange_order_id: str) -> bool: ...

    async def balances(self) -> dict[str, float]: ...

    async def close(self) -> None: ...
