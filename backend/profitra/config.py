"""Central, validated configuration for PROFITRA.

Secrets are read from the environment (or a local, git-ignored .env file) only.
Risk limits are labelled ``frozen=True`` at the settings level so no runtime
component can mutate them; changing them requires editing configuration and
restarting the process, never an AI decision or an API call.
"""

from __future__ import annotations

import os
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    DEVELOPMENT = "development"
    PAPER = "paper"
    LIVE = "live"


class TradingMode(StrEnum):
    DEVELOPMENT = "DEVELOPMENT"
    PAPER = "PAPER"
    LIVE = "LIVE"


class LLMProviderName(StrEnum):
    GROQ = "groq"
    GEMINI = "gemini"
    OPENROUTER = "openrouter"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PROFITRA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Core
    environment: Environment = Environment.DEVELOPMENT
    log_level: str = "INFO"
    timezone: str = "UTC"
    state_dir: Path = Path("./data")
    database_url: str = "sqlite+aiosqlite:///./data/profitra.db"

    # Security
    api_token: str = ""
    jwt_secret: str = ""
    telegram_allowed_user_ids: str = ""
    telegram_bot_token: str = ""
    telegram_mode: str = "polling"
    telegram_webhook_url: str = ""
    telegram_webhook_secret: str = ""

    # Trading / capital
    trading_mode: TradingMode = TradingMode.PAPER
    live_trading_enabled: bool = False
    initial_capital: float = 1000.0
    quote_currency: str = "USD"

    # Market data
    kraken_enabled: bool = True
    kraken_pairs: str = "XBT/USD,ETH/USD,SOL/USD"
    market_universe_auto: bool = True
    market_universe_size: int = 24
    market_candidates_per_cycle: int = 16
    market_scan_interval_seconds: int = 300
    kraken_requests_per_minute: int = 20

    # Cloud LLM
    llm_provider: LLMProviderName = LLMProviderName.GROQ
    llm_provider_order: str = "groq,gemini,openrouter"
    llm_model: str = "openai/gpt-oss-120b"
    gemini_model: str = "gemini-3.8-flash"
    openrouter_model: str = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
    groq_api_key: str = ""
    gemini_api_key: str = ""
    openrouter_api_key: str = ""
    llm_daily_token_budget: int = 200_000
    llm_daily_request_budget: int = 200
    llm_timeout_seconds: int = 20
    llm_cache_ttl_seconds: int = 3600

    # News
    news_enabled: bool = True
    news_sources: str = (
        "https://www.coindesk.com/arc/outboundfeeds/rss/,https://cointelegraph.com/rss"
    )
    news_check_interval_seconds: int = 900

    # Immutable-by-policy risk limits (frozen dataclass-like fields)
    risk_per_trade_pct: float = Field(default=1.0, frozen=True)
    risk_daily_loss_pct: float = Field(default=2.0, frozen=True)
    risk_max_drawdown_pct: float = Field(default=10.0, frozen=True)
    risk_max_position_pct: float = Field(default=10.0, frozen=True)
    min_paper_days_before_live: int = Field(default=30, frozen=True)

    # Execution
    order_idempotency_ttl_seconds: int = 86400
    quote_max_age_seconds: int = 60
    paper_take_profit_pct: float = 2.0
    paper_stop_loss_pct: float = 1.0
    paper_min_opportunity_score: float = 0.12
    paper_consensus_min: float = 0.25
    paper_position_pct: float = 0.10
    paper_min_confidence: float = 0.40

    # Backups
    backup_enabled: bool = True
    backup_interval_hours: int = 6
    backup_retention_days: int = 30
    backup_dir: Path = Path("./backups")
    backup_rclone_remote: str = ""

    # API
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    api_rate_limit_per_minute: int = 120

    @field_validator("log_level")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.upper()

    @field_validator("kraken_pairs", "news_sources", "telegram_allowed_user_ids")
    @classmethod
    def _strip_list(cls, v: str) -> str:
        return ",".join(p.strip() for p in v.split(",") if p.strip())

    @model_validator(mode="after")
    def _validate(self) -> Settings:
        if self.initial_capital <= 0:
            raise ValueError("initial_capital must be positive")
        if self.risk_per_trade_pct <= 0 or self.risk_per_trade_pct > 5:
            raise ValueError("risk_per_trade_pct outside safe range (0, 5]")
        if self.risk_daily_loss_pct <= 0 or self.risk_daily_loss_pct > 10:
            raise ValueError("risk_daily_loss_pct outside safe range (0, 10]")
        if self.risk_max_drawdown_pct <= 0 or self.risk_max_drawdown_pct > 50:
            raise ValueError("risk_max_drawdown_pct outside safe range (0, 50]")
        if self.llm_daily_token_budget < 0 or self.llm_daily_request_budget < 0:
            raise ValueError("LLM budgets cannot be negative")
        return self

    @property
    def allowed_telegram_user_ids(self) -> frozenset[int]:
        ids: set[int] = set()
        for raw in filter(None, self.telegram_allowed_user_ids.split(",")):
            try:
                ids.add(int(raw))
            except ValueError:
                continue
        return frozenset(ids)

    @property
    def kraken_pair_list(self) -> tuple[str, ...]:
        return tuple(filter(None, self.kraken_pairs.split(",")))

    @property
    def news_source_list(self) -> tuple[str, ...]:
        return tuple(filter(None, self.news_sources.split(",")))

    @property
    def is_live(self) -> bool:
        """True only when all three independent gates are open."""
        return (
            self.trading_mode == TradingMode.LIVE
            and self.live_trading_enabled
            and self.environment == Environment.LIVE
        )

    def public_dict(self) -> dict[str, object]:
        """Safe to expose via API — contains no secrets."""
        return {
            "environment": self.environment.value,
            "trading_mode": self.trading_mode.value,
            "live_trading_enabled": self.live_trading_enabled,
            "quote_currency": self.quote_currency,
            "kraken_enabled": self.kraken_enabled,
            "llm_provider": self.llm_provider.value,
            "llm_model": self.llm_model,
            "risk_limits": {
                "risk_per_trade_pct": self.risk_per_trade_pct,
                "risk_daily_loss_pct": self.risk_daily_loss_pct,
                "risk_max_drawdown_pct": self.risk_max_drawdown_pct,
                "risk_max_position_pct": self.risk_max_position_pct,
                "min_paper_days_before_live": self.min_paper_days_before_live,
            },
            "news_enabled": self.news_enabled,
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cache settings so all modules share one immutable view."""
    return Settings(_env_file=os.getenv("PROFITRA_ENV_FILE", ".env"))
