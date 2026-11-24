"""Telegram owner allow-list and control audit trail (fail closed)."""

from __future__ import annotations

from profitra.config import Settings, get_settings
from profitra.db.base import session_scope
from profitra.db.repositories import EventRepository


def is_allowed(user_id: int | None, settings: Settings | None = None) -> bool:
    settings = settings or get_settings()
    if user_id is None:
        return False
    allowed = settings.allowed_telegram_user_ids
    return bool(allowed) and user_id in allowed  # empty allow-list denies everyone


def is_owner(user_id: int | None, settings: Settings | None = None) -> bool:
    """Owners are the configured allow-list; control actions require owner status."""
    return is_allowed(user_id, settings)


async def audit_command(user_id: int | None, command: str, *, outcome: str = "OK") -> None:
    async with session_scope() as session:
        await EventRepository(session).audit(
            actor=f"telegram:{user_id or 'unknown'}", action=command,
            target="telegram_bot", outcome=outcome,
        )
