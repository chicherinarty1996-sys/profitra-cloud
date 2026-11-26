"""Bybit V5 spot adapter for future LIVE use.

Only order/wallet endpoints are implemented — there are no deposit, withdrawal
or withdrawal-address methods. Keys are supplied by the owner at runtime.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from profitra.core.errors import OrderError
from profitra.core.logging import get_logger
from profitra.exchanges.symbols import exchange_symbol

logger = get_logger(__name__)


class BybitPrivateAdapter:
    name = "bybit"
    MAINNET = "https://api.bybit.com"
    TESTNET = "https://api-testnet.bybit.com"
    RECV_WINDOW = "5000"

    def __init__(
        self,
        api_key: str | None = None,
        api_secret: str | None = None,
        *,
        enabled: bool = False,
        testnet: bool = False,
        client: httpx.AsyncClient | None = None,
        bridge_url: str | None = None,
        bridge_token: str | None = None,
    ) -> None:
        self._key = api_key or os.getenv("PROFITRA_BYBIT_API_KEY", "")
        self._secret = api_secret or os.getenv("PROFITRA_BYBIT_API_SECRET", "")
        self.enabled = bool(enabled and self._key and self._secret)
        self.testnet = testnet
        self.base = self.TESTNET if testnet else self.MAINNET
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(20.0))
        self._bridge_url = (
            bridge_url if bridge_url is not None
            else os.getenv("PROFITRA_BYBIT_BRIDGE_URL", "")
        ).rstrip("/")
        self._bridge_token = (
            bridge_token if bridge_token is not None
            else os.getenv("PROFITRA_BYBIT_BRIDGE_TOKEN", "")
        )
        self._orders: dict[str, dict[str, Any]] = {}
        self._time_offset_ms = 0
        self._time_synced = False

    async def _send(
        self, method: str, url: str, headers: dict[str, str], body: str | None,
    ) -> tuple[int, str]:
        """Send a request directly or through the RF-region relay.

        Signing stays in this process: the relay only forwards the already
        signed request from a non-blocked IP and never holds the API secret.
        """
        if self._bridge_url:
            if not self._bridge_token:
                raise OrderError("Bybit bridge token is not configured")
            try:
                response = await self._client.post(
                    self._bridge_url,
                    json={
                        "token": self._bridge_token,
                        "method": method,
                        "url": url,
                        "headers": headers,
                        "body": body,
                    },
                )
                payload = response.json()
                inner = payload
                if isinstance(payload.get("body"), str):
                    try:
                        inner = json.loads(payload["body"])
                    except ValueError:
                        inner = {}
                status = int(inner.get("status_code", payload.get("statusCode", 502)))
                return status, str(inner.get("text", ""))
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                raise OrderError(
                    f"Bybit bridge request failed: {exc.__class__.__name__}"
                ) from exc
        try:
            response = await self._client.request(
                method, url, headers=headers, content=body,
            )
        except httpx.HTTPError as exc:
            raise OrderError(f"Bybit request failed: {exc.__class__.__name__}") from exc
        return response.status_code, response.text

    async def _sync_time(self) -> None:
        if self._time_synced:
            return
        try:
            status, text = await self._send("GET", f"{self.base}/v5/market/time", {}, None)
            if status == 200:
                payload = json.loads(text)
                server_ms = int((payload.get("result") or {}).get("timeNano", 0)) // 1_000_000
                if server_ms:
                    self._time_offset_ms = server_ms - int(time.time() * 1000)
        except Exception as exc:  # noqa: BLE001 - fall back to local clock
            logger.debug("Bybit time sync failed", extra={"error": str(exc)[:100]})
        finally:
            self._time_synced = True

    def _sign(self, query: str = "", body: str = "") -> dict[str, str]:
        timestamp = str(int(time.time() * 1000) + self._time_offset_ms)
        payload = timestamp + self._key + self.RECV_WINDOW + (query or body)
        signature = hmac.new(
            self._secret.encode(), payload.encode(), hashlib.sha256
        ).hexdigest()
        return {
            "X-BAPI-API-KEY": self._key,
            "X-BAPI-TIMESTAMP": timestamp,
            "X-BAPI-SIGN": signature,
            "X-BAPI-RECV-WINDOW": self.RECV_WINDOW,
            "Content-Type": "application/json",
        }

    async def _request(
        self, method: str, path: str, *, params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.enabled:
            raise OrderError("Bybit private adapter is disabled (LIVE not approved or keys missing)")
        await self._sync_time()
        query = urlencode(params) if params else ""
        body_text = json.dumps(body, separators=(",", ":")) if body else ""
        url = f"{self.base}{path}" + (f"?{query}" if query else "")
        status, text = await self._send(
            method, url, self._sign(query, body_text), body_text or None,
        )
        if status >= 400:
            raise OrderError(f"Bybit request failed: HTTP {status} {text[:120]}")
        try:
            payload = json.loads(text)
        except ValueError as exc:
            raise OrderError(
                f"Bybit returned non-JSON ({status}): {text[:160]}"
            ) from exc
        if int(payload.get("retCode", -1)) != 0:
            raise OrderError(f"Bybit API error: {str(payload.get('retMsg'))[:200]}")
        return dict(payload.get("result") or {})

    async def place_order(
        self, *, symbol: str, side: str, amount: float, reference_price: float,
        idempotency_key: str,
    ) -> dict[str, Any]:
        existing = self._orders.get(idempotency_key)
        if existing:
            return existing
        body = {
            "category": "spot",
            "symbol": exchange_symbol(symbol, "bybit"),
            "side": "Buy" if side.upper() == "BUY" else "Sell",
            "orderType": "Market",
            "qty": str(amount),
            "orderLinkId": idempotency_key,
        }
        result = await self._request("POST", "/v5/order/create", body=body)
        order_id = result.get("orderId") or idempotency_key
        record = {
            "exchange_order_id": order_id, "order_link_id": idempotency_key,
            "status": "SENT", "idempotency_key": idempotency_key,
        }
        self._orders[idempotency_key] = record
        logger.info("Bybit order submitted", extra={
            "idempotency_key": idempotency_key, "testnet": self.testnet,
        })
        return record

    async def query_order(self, *, idempotency_key: str) -> dict[str, Any] | None:
        record = self._orders.get(idempotency_key)
        result = await self._request("GET", "/v5/order/realtime", params={
            "category": "spot", "orderLinkId": idempotency_key,
        })
        rows = result.get("list") or []
        if not rows:
            return record
        row = rows[0]
        status = str(row.get("orderStatus", "SENT")).upper()
        if record is None:
            record = {"idempotency_key": idempotency_key}
        record.update({
            "exchange_order_id": row.get("orderId") or record.get("exchange_order_id"),
            "status": status,
            "filled_amount": float(row.get("cumExecQty") or 0),
            "avg_price": float(row.get("avgPrice") or 0),
        })
        return record

    async def cancel_order(self, *, exchange_order_id: str) -> bool:
        await self._request("POST", "/v5/order/cancel", body={
            "category": "spot", "orderId": exchange_order_id,
        })
        return True

    async def balances(self) -> dict[str, float]:
        result = await self._request("GET", "/v5/account/wallet-balance", params={
            "accountType": "UNIFIED",
        })
        coins = (result.get("list") or [{}])[0].get("coin") or []
        return {
            str(c["coin"]): float(c.get("availableToWithdraw") or c.get("walletBalance") or 0)
            for c in coins if c.get("coin")
        }

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
