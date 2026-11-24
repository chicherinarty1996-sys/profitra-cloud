"""Kraken spot adapter for future LIVE use.

IMPORTANT: this adapter contains withdrawal-capable endpoints nowhere, requires
explicitly supplied keys with trade-only permissions, and is never invoked by
the default PAPER pipeline. The owner must enable LIVE through independent gates.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
from typing import Any

import httpx

from profitra.core.errors import OrderError
from profitra.core.logging import get_logger

logger = get_logger(__name__)


class KrakenPrivateAdapter:
    name = "kraken"
    BASE = "https://api.kraken.com"

    def __init__(
        self,
        api_key: str | None = None,
        api_secret: str | None = None,
        *,
        enabled: bool = False,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        # Keys are read from the environment, never from source or config files.
        self._key = api_key or os.getenv("PROFITRA_KRAKEN_API_KEY", "")
        self._secret = api_secret or os.getenv("PROFITRA_KRAKEN_API_SECRET", "")
        self.enabled = enabled and bool(self._key and self._secret)
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(15.0))
        self._orders: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _pair(symbol: str) -> str:
        return symbol.replace("/", "").upper()

    def _sign(self, path: str, data: dict[str, Any]) -> dict[str, str]:
        nonce = str(int(time.time() * 1000))
        payload = "&".join(f"{k}={v}" for k, v in {"nonce": nonce, **data}.items())
        secret = base64.b64decode(self._secret)
        message = (nonce + payload).encode()
        sha = hashlib.sha256(message).digest()
        signature = base64.b64encode(hmac.new(secret, path.encode() + sha, hashlib.sha512).digest()).decode()
        return {"API-Key": self._key, "API-Sign": signature, "Content-Type": "application/x-www-form-urlencoded"}

    async def _post(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        if not self.enabled:
            raise OrderError("Kraken private adapter is disabled (LIVE not approved)")
        headers = self._sign(path, data)
        payload = {"nonce": str(int(time.time() * 1000)), **data}
        response = await self._client.post(f"{self.BASE}{path}", data=payload, headers=headers)
        response.raise_for_status()
        body = response.json()
        if body.get("error"):
            raise OrderError(f"Kraken API error: {str(body['error'])[:200]}")
        return body.get("result", {})

    async def place_order(
        self, *, symbol: str, side: str, amount: float, reference_price: float,
        idempotency_key: str,
    ) -> dict[str, Any]:
        # Kraken has no native client order ID on AddOrder. We persist the key
        # before sending and resolve unknown outcomes via QueryOrders only.
        if idempotency_key in self._orders:
            return self._orders[idempotency_key]
        data = {
            "pair": self._pair(symbol), "type": side.lower(),
            "ordertype": "market", "volume": str(amount),
        }
        result = await self._post("/0/private/AddOrder", data)
        txid = (result.get("txid") or [None])[0]
        record = {"exchange_order_id": txid, "status": "SENT", "idempotency_key": idempotency_key}
        self._orders[idempotency_key] = record
        logger.info("live order submitted", extra={"idempotency_key": idempotency_key, "txid": txid})
        return record

    async def query_order(self, *, idempotency_key: str) -> dict[str, Any] | None:
        record = self._orders.get(idempotency_key)
        if not record or not record.get("exchange_order_id"):
            return None
        result = await self._post("/0/private/QueryOrders", {"txid": record["exchange_order_id"]})
        details = next(iter(result.values()), {})
        record["status"] = details.get("status", record["status"])
        record["filled_amount"] = float(details.get("vol_exec", 0) or 0)
        record["avg_price"] = float(details.get("price", 0) or 0)
        return record

    async def cancel_order(self, *, exchange_order_id: str) -> bool:
        await self._post("/0/private/CancelOrder", {"txid": exchange_order_id})
        return True

    async def balances(self) -> dict[str, float]:
        result = await self._post("/0/private/Balance", {})
        return {k: float(v) for k, v in result.items()}

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
