"""Provider-independent Cloud LLM interface. No local models are supported."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class LLMResponse:
    text: str
    provider: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    cached: bool = False


@runtime_checkable
class CloudLLMProvider(Protocol):
    name: str
    model: str

    @property
    def available(self) -> bool: ...

    async def complete(
        self,
        prompt: str,
        *,
        system: str = "",
        max_tokens: int = 512,
        temperature: float = 0.2,
    ) -> LLMResponse: ...
