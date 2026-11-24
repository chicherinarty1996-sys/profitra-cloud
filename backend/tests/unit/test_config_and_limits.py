"""Configuration gates and immutable risk limits."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from profitra.config import Settings, TradingMode, get_settings
from profitra.risk.limits import RiskLimits


def test_live_requires_three_independent_gates():
    settings = Settings(
        trading_mode=TradingMode.LIVE,
        live_trading_enabled=True,
        environment="live",
        api_token="x",
    )
    assert settings.is_live is True
    assert Settings(trading_mode=TradingMode.LIVE, live_trading_enabled=True).is_live is False
    assert Settings(trading_mode=TradingMode.LIVE, environment="live").is_live is False
    assert Settings(live_trading_enabled=True, environment="live").is_live is False


def test_risk_limits_are_frozen_and_safe():
    settings = get_settings()
    limits = RiskLimits.from_settings(settings)
    with pytest.raises((ValidationError, TypeError, ValueError)):
        settings.risk_per_trade_pct = 50.0  # type: ignore[misc]
    assert limits.max_leverage == 1.0
    assert not limits.allow_margin
    assert not limits.allow_futures
    assert not limits.allow_options
    assert limits.max_risk_amount(1000) == 10.0
    assert limits.daily_loss_amount(1000) == 20.0
    assert limits.max_drawdown_amount(1000) == 100.0


def test_public_config_has_no_secrets():
    settings = Settings(api_token="super-secret", telegram_bot_token="top-secret",
                        groq_api_key="another-secret")
    public = settings.public_dict()
    text = str(public)
    assert "secret" not in text.lower()
    assert public["risk_limits"]["risk_per_trade_pct"] == 1.0
