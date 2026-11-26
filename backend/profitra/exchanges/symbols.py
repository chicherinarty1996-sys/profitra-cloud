"""Symbol mapping between the internal canonical form and exchange tickers."""

from __future__ import annotations

_BASE_ALIASES = {"XBT": "BTC", "BTC": "BTC", "ETH": "ETH", "SOL": "SOL"}
_QUOTE_ALIASES = {"USDT": "USDT", "USDC": "USDC", "EUR": "EUR", "USD": "USD"}


def canonical_symbol(symbol: str) -> str:
    """Normalise XBT/USD and BTCUSDT into a single BASE/QUOTE form."""
    text = symbol.upper().replace("-", "/").replace("_", "/")
    if "/" not in text:
        for quote in ("USDT", "USDC", "USD", "EUR"):
            if text.endswith(quote) and len(text) > len(quote):
                text = f"{text[:-len(quote)]}/{quote}"
                break
        else:
            return text
    if "/" not in text:
        return text
    base, quote = text.split("/", 1)
    base = _BASE_ALIASES.get(base, base)
    quote = _QUOTE_ALIASES.get(quote, quote)
    return f"{base}/{quote}"


def exchange_symbol(symbol: str, exchange: str = "bybit") -> str:
    canonical = canonical_symbol(symbol)
    base, quote = canonical.split("/", 1)
    if exchange == "kraken":
        mapped_base = "XBT" if base == "BTC" else base
        return f"{mapped_base}{quote}"
    if exchange == "coinbase":
        mapped_base = "BTC" if base == "BTC" else base
        return f"{mapped_base}-{quote}"
    # Bybit has no fiat-spot USD pairs; USDT is the quote for BTC/ETH/SOL.
    bybit_quote = "USDT" if quote == "USD" else quote
    return f"{base}{bybit_quote}"


def from_exchange_symbol(symbol: str, exchange: str = "bybit") -> str:
    return canonical_symbol(symbol if exchange == "bybit" else symbol)
