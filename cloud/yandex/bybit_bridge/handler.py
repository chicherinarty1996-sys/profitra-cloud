"""Minimal relay that forwards pre-signed Bybit requests from a Russian IP.

The API secret never reaches this function: requests arrive already signed,
and the signature is valid for a 5-second window only. Destinations are
hard-coded to Bybit V5 hosts, so the function cannot be used as an open proxy.
"""

from __future__ import annotations

import base64
import hmac
import json
import os
from urllib.parse import urlparse

import httpx

ALLOWED_HOSTS = {"api.bybit.com", "api-testnet.bybit.com"}
ALLOWED_METHODS = {"GET", "POST"}
ALLOWED_HEADERS = {
    "accept",
    "content-type",
    "x-bapi-api-key",
    "x-bapi-timestamp",
    "x-bapi-sign",
    "x-bapi-recv-window",
    "x-bapi-limit",
    "x-bapi-limit-status",
}
TOKEN = os.environ.get("BRIDGE_TOKEN", "")
MAX_TEXT = 65_536


def _response(status: int, payload: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(payload, separators=(",", ":")),
        "isBase64Encoded": False,
    }


def _parse_request(event: dict) -> dict:
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8", "replace")
    if isinstance(body, dict):
        return body
    try:
        return json.loads(body)
    except (TypeError, ValueError):
        return {}


async def handler(event: dict, context: object) -> dict:
    req = _parse_request(event)
    if not TOKEN or not hmac.compare_digest(str(req.get("token", "")), TOKEN):
        return _response(401, {"error": "unauthorized"})

    method = str(req.get("method", "")).upper()
    if method not in ALLOWED_METHODS:
        return _response(403, {"error": "method not allowed"})

    url = str(req.get("url", ""))
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in ALLOWED_HOSTS
        or not parsed.path.startswith("/v5/")
    ):
        return _response(403, {"error": "forbidden target"})

    headers = {
        str(key): str(value)
        for key, value in (req.get("headers") or {}).items()
        if str(key).lower() in ALLOWED_HEADERS
    }
    body = req.get("body")
    if body is not None:
        body = str(body)[:MAX_TEXT]

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
            upstream = await client.request(method, url, headers=headers, content=body)
    except httpx.HTTPError as exc:
        return _response(502, {"error": f"upstream: {exc.__class__.__name__}"})

    return _response(200, {
        "status_code": upstream.status_code,
        "text": upstream.text[:MAX_TEXT],
    })
