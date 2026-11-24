"""Domain-specific exceptions.

Every exception carries a stable ``code`` that is safe to expose through the
API and to send to Telegram (never include secrets or raw stack traces).
"""

from __future__ import annotations


class ProfitRaError(Exception):
    code = "INTERNAL_ERROR"

    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def public(self) -> dict[str, object]:
        return {"code": self.code, "message": self.message, "details": self.details}


class ConfigError(ProfitRaError):
    code = "CONFIG_ERROR"


class DataError(ProfitRaError):
    code = "DATA_ERROR"


class StaleQuoteError(DataError):
    code = "STALE_QUOTE"


class ProviderUnavailableError(DataError):
    code = "PROVIDER_UNAVAILABLE"


class RiskViolation(ProfitRaError):
    code = "RISK_VIOLATION"


class InsufficientBalanceError(RiskViolation):
    code = "INSUFFICIENT_BALANCE"


class LossLimitError(RiskViolation):
    code = "LOSS_LIMIT_REACHED"


class DrawdownLimitError(RiskViolation):
    code = "DRAWDOWN_LIMIT_REACHED"


class TradingHaltedError(RiskViolation):
    code = "TRADING_HALTED"


class LiveTradingNotAllowedError(RiskViolation):
    code = "LIVE_NOT_ALLOWED"


class DuplicateOrderError(ProfitRaError):
    code = "DUPLICATE_ORDER"


class OrderError(ProfitRaError):
    code = "ORDER_ERROR"


class LLMUnavailableError(ProfitRaError):
    code = "LLM_UNAVAILABLE"


class LLMBudgetExceededError(LLMUnavailableError):
    code = "LLM_BUDGET_EXCEEDED"


class SafetyError(ProfitRaError):
    """External content tried to alter instructions/settings — prompt injection."""

    code = "UNTRUSTED_CONTENT_REJECTED"
