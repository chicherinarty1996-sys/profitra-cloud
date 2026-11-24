"""Hard daily quotas for free-tier LLM APIs, persisted so restarts cannot reset them."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime

from profitra.config import Settings, get_settings
from profitra.core.errors import LLMBudgetExceededError
from profitra.db.base import session_scope
from profitra.db.repositories import SettingsRepository


@dataclass(slots=True)
class Usage:
    requests: int = 0
    tokens_in: int = 0
    tokens_out: int = 0


class LLMBudget:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._lock = asyncio.Lock()
        self._usage = Usage()

    @property
    def key(self) -> str:
        return "llm_usage_" + datetime.now(UTC).strftime("%Y-%m-%d")

    async def load(self) -> Usage:
        async with session_scope() as session:
            data = await SettingsRepository(session).get(self.key, {})
        return Usage(
            requests=int(data.get("requests", 0)),
            tokens_in=int(data.get("tokens_in", 0)),
            tokens_out=int(data.get("tokens_out", 0)),
        )

    async def _persist(self, usage: Usage) -> None:
        async with session_scope() as session:
            await SettingsRepository(session).set(self.key, {
                "requests": usage.requests, "tokens_in": usage.tokens_in, "tokens_out": usage.tokens_out,
            })

    async def check(self, *, estimated_tokens: int = 0) -> Usage:
        async with self._lock:
            if self._usage.requests == 0:
                self._usage = await self.load()
            if (
                self._usage.requests >= self.settings.llm_daily_request_budget
                or self._usage.tokens_in + self._usage.tokens_out + estimated_tokens
                > self.settings.llm_daily_token_budget
            ):
                raise LLMBudgetExceededError("daily free-tier LLM budget exhausted")
            return Usage(self._usage.requests, self._usage.tokens_in, self._usage.tokens_out)

    async def record(self, *, tokens_in: int = 0, tokens_out: int = 0) -> None:
        async with self._lock:
            self._usage.requests += 1
            self._usage.tokens_in += max(tokens_in, 0)
            self._usage.tokens_out += max(tokens_out, 0)
            await self._persist(self._usage)

    def snapshot(self) -> dict[str, int]:
        return {
            "requests": self._usage.requests,
            "tokens_in": self._usage.tokens_in,
            "tokens_out": self._usage.tokens_out,
            "daily_request_limit": self.settings.llm_daily_request_budget,
            "daily_token_limit": self.settings.llm_daily_token_budget,
        }
