"""API authentication, rate limiting and idempotency helpers."""

from __future__ import annotations

import secrets
import time
from collections import defaultdict, deque

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from profitra.config import Settings, get_settings
from profitra.core.logging import get_logger
from profitra.db.base import session_scope
from profitra.db.repositories import SettingsRepository

logger = get_logger(__name__)
_bearer = HTTPBearer(auto_error=False)
_requests: dict[str, deque[float]] = defaultdict(deque)


async def ensure_api_token(settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    if settings.api_token:
        return settings.api_token
    async with session_scope() as session:
        repo = SettingsRepository(session)
        token = await repo.get("api_token_generated")
        if not token:
            token = secrets.token_urlsafe(32)
            await repo.set("api_token_generated", token, protected=True)
    logger.warning("no PROFITRA_API_TOKEN configured; using a generated local token")
    return str(token)


async def verify_auth(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> str:
    settings: Settings = request.app.state.settings
    now = time.monotonic()
    ip = request.client.host if request.client else "unknown"
    window = _requests[ip]
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= settings.api_rate_limit_per_minute:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="rate limit exceeded")
    window.append(now)

    expected = await ensure_api_token(settings)
    if credentials is None or not secrets.compare_digest(credentials.credentials, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid API token")
    return ip


def idempotency_key(request: Request) -> str | None:
    return request.headers.get("Idempotency-Key")
