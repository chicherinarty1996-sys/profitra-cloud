"""API authentication, rate limiting and idempotency helpers."""

from __future__ import annotations

import hashlib
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from profitra.config import Settings, get_settings
from profitra.core.logging import get_logger
from profitra.db.base import session_scope
from profitra.db.repositories import SettingsRepository

logger = get_logger(__name__)
_bearer = HTTPBearer(auto_error=False)
_requests: dict[str, deque[float]] = defaultdict(deque)
_WINDOW_SECONDS = 60
_MAX_TRACKED_KEYS = 4096


@dataclass(frozen=True, slots=True)
class Principal:
    """Authenticated caller, derived only from a verified token and its source IP."""

    ip: str
    token_fingerprint: str

    @property
    def actor(self) -> str:
        # AuditLog.actor is 64 chars; the raw token is never recorded.
        return f"api:{self.ip}:{self.token_fingerprint}"[:64]


def _prune_window(key: str, window: deque[float], now: float) -> None:
    while window and now - window[0] > _WINDOW_SECONDS:
        window.popleft()
    if not window:
        _requests.pop(key, None)


def _prune_stale(now: float) -> None:
    """Bound memory when many distinct keys are seen over the process lifetime."""
    for key, window in list(_requests.items()):
        _prune_window(key, window, now)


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
) -> Principal:
    settings: Settings = request.app.state.settings
    expected = await ensure_api_token(settings)
    if credentials is None or not secrets.compare_digest(credentials.credentials, expected):
        # Rate limiting only counts authenticated traffic: an attacker must know
        # the token to consume a slot, and cannot exhaust another caller's quota.
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid API token")

    now = time.monotonic()
    if len(_requests) > _MAX_TRACKED_KEYS:
        _prune_stale(now)
    ip = request.client.host if request.client else "unknown"
    token_fingerprint = hashlib.sha256(credentials.credentials.encode()).hexdigest()[:12]
    key = f"{ip}:{token_fingerprint}"
    window = _requests.get(key)
    if window is None:
        window = deque()
        _requests[key] = window
    while window and now - window[0] > _WINDOW_SECONDS:
        window.popleft()
    if len(window) >= settings.api_rate_limit_per_minute:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="rate limit exceeded")
    window.append(now)
    return Principal(ip=ip, token_fingerprint=token_fingerprint)


def idempotency_key(request: Request) -> str | None:
    return request.headers.get("Idempotency-Key")
