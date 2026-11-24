"""Free-tier Cloud LLM providers (Groq, Gemini, OpenRouter).

Every implementation honours a timeout and never writes keys to logs. If no key
is configured, the provider reports itself unavailable and AI Core falls back
to deterministic analysis.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from profitra.ai.provider import LLMResponse
from profitra.config import LLMProviderName, Settings, get_settings
from profitra.core.errors import LLMUnavailableError
from profitra.core.logging import get_logger
from profitra.core.utils import retry_async, to_decimal

logger = get_logger(__name__)


class _OpenAICompatibleProvider:
    def __init__(self, *, name: str, api_key: str, base_url: str, model: str,
                 settings: Settings, headers: dict[str, str] | None = None) -> None:
        self.name = name
        self.model = model
        self._api_key = api_key
        self._base_url = base_url
        self._settings = settings
        self._extra_headers = headers or {}

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    async def complete(
        self, prompt: str, *, system: str = "", max_tokens: int = 512, temperature: float = 0.2
    ) -> LLMResponse:
        if not self.available:
            raise LLMUnavailableError(f"{self.name} API key is not configured")
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload = {
            "model": self.model, "messages": messages,
            "max_tokens": max_tokens, "temperature": temperature,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            **self._extra_headers,
        }

        async def call() -> LLMResponse:
            try:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(self._settings.llm_timeout_seconds)
                ) as client:
                    response = await client.post(
                        f"{self._base_url}/chat/completions", json=payload, headers=headers
                    )
                    if response.status_code in (401, 403, 429):
                        raise LLMUnavailableError(
                            f"{self.name} rejected request (HTTP {response.status_code})"
                        )
                    response.raise_for_status()
                    data = response.json()
            except httpx.HTTPError as exc:
                raise LLMUnavailableError(f"{self.name} request failed: {exc.__class__.__name__}") from exc
            return LLMResponse(
                text=str(data["choices"][0]["message"]["content"]),
                provider=self.name, model=self.model,
                tokens_in=int(data.get("usage", {}).get("prompt_tokens", 0)),
                tokens_out=int(data.get("usage", {}).get("completion_tokens", 0)),
            )

        return await retry_async(call, attempts=2, base_delay=0.6,
                                 exceptions=(LLMUnavailableError,))


class GroqProvider(_OpenAICompatibleProvider):
    def __init__(self, settings: Settings) -> None:
        super().__init__(
            name="groq", api_key=settings.groq_api_key,
            base_url="https://api.groq.com/openai/v1",
            model=settings.llm_model, settings=settings,
        )


class OpenRouterProvider(_OpenAICompatibleProvider):
    def __init__(self, settings: Settings) -> None:
        super().__init__(
            name="openrouter", api_key=settings.openrouter_api_key,
            base_url="https://openrouter.ai/api/v1",
            model=settings.llm_model, settings=settings,
            headers={"HTTP-Referer": "https://github.com/profitra", "X-Title": "PROFITRA"},
        )


class GeminiProvider:
    name = "gemini"

    def __init__(self, settings: Settings) -> None:
        self._api_key = settings.gemini_api_key
        self.model = settings.llm_model if settings.llm_model.startswith("gemini") else "gemini-2.0-flash"
        self._settings = settings

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    async def complete(
        self, prompt: str, *, system: str = "", max_tokens: int = 512, temperature: float = 0.2
    ) -> LLMResponse:
        if not self.available:
            raise LLMUnavailableError("Gemini API key is not configured")
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent"
        )
        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"maxOutputTokens": max_tokens, "temperature": temperature},
        }
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self._settings.llm_timeout_seconds)
            ) as client:
                response = await client.post(
                    url, json=payload, headers={"x-goog-api-key": self._api_key}
                )
                if response.status_code in (401, 403, 429):
                    raise LLMUnavailableError(f"gemini rejected request (HTTP {response.status_code})")
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPError as exc:
            raise LLMUnavailableError(f"gemini request failed: {exc.__class__.__name__}") from exc
        text = data["candidates"][0]["content"]["parts"][0].get("text", "")
        usage = data.get("usageMetadata", {})
        return LLMResponse(
            text=str(text), provider=self.name, model=self.model,
            tokens_in=int(usage.get("promptTokenCount", 0)),
            tokens_out=int(usage.get("candidatesTokenCount", 0)),
        )


class ProviderRouter:
    """Try configured free providers in order; never fall back to a paid model."""

    def __init__(self, providers: list[Any], *, model: str = "") -> None:
        self.providers = [p for p in providers if p is not None]
        self.name = "router"
        self.model = model or (self.providers[0].model if self.providers else "none")
        self._cooldown: dict[str, float] = {}
        self.last_errors: dict[str, str] = {}

    @property
    def available(self) -> bool:
        return bool(self.providers)

    async def complete(self, prompt: str, *, system: str = "", max_tokens: int = 512,
                       temperature: float = 0.2) -> LLMResponse:
        now = time.monotonic()
        usable = [p for p in self.providers
                  if getattr(p, "available", False) and self._cooldown.get(p.name, 0) <= now]
        if not usable:
            raise LLMUnavailableError("no free LLM provider is currently available")
        last: Exception | None = None
        for provider in usable:
            try:
                response = await provider.complete(
                    prompt, system=system, max_tokens=max_tokens, temperature=temperature
                )
                self.model = getattr(provider, "model", self.model)
                return response
            except Exception as exc:  # noqa: BLE001 - rotate on any provider/quota failure
                last = exc
                self.last_errors[provider.name] = str(exc)[:200]
                self._cooldown[provider.name] = time.monotonic() + 300
                logger.warning("LLM provider failed, rotating", extra={
                    "provider": provider.name, "error": str(exc)[:120],
                })
        raise LLMUnavailableError(f"all free LLM providers failed: {last}")

    def status(self) -> dict[str, Any]:
        return {
            "providers": [getattr(p, "name", "?") for p in self.providers],
            "available": self.available,
            "last_errors": self.last_errors,
        }


def build_providers(settings: Settings | None = None) -> list[Any]:
    settings = settings or get_settings()
    factories: dict[str, Any] = {
        "groq": (GroqProvider, settings.groq_api_key),
        "gemini": (GeminiProvider, settings.gemini_api_key),
        "openrouter": (OpenRouterProvider, settings.openrouter_api_key),
    }
    providers: list[Any] = []
    for name in settings.llm_provider_order.split(","):
        factory, key = factories.get(name.strip().lower(), (None, ""))
        if factory and key:
            providers.append(factory(settings))
    return providers


def build_provider(settings: Settings | None = None) -> Any:
    """Return a configured provider or None when no free key is available."""
    settings = settings or get_settings()
    mapping = {
        LLMProviderName.GROQ: (GroqProvider, settings.groq_api_key),
        LLMProviderName.GEMINI: (GeminiProvider, settings.gemini_api_key),
        LLMProviderName.OPENROUTER: (OpenRouterProvider, settings.openrouter_api_key),
    }
    factory, key = mapping[settings.llm_provider]
    if not key:
        logger.info("no LLM key configured for selected provider; deterministic mode active",
                    extra={"provider": settings.llm_provider.value})
        return None
    return factory(settings)


def extract_json(text: str) -> dict[str, Any]:
    """Parse a JSON object from an LLM reply, tolerating markdown fences."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("```", 2)[1]
        if cleaned.lstrip().startswith("json"):
            cleaned = cleaned.lstrip()[4:]
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in LLM response")
    value = json.loads(cleaned[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("LLM JSON is not an object")
    return value


def estimate_tokens(text: str) -> int:
    # Deliberately conservative: ~3 characters per token.
    return max(1, int(to_decimal(len(text)) / 3))
