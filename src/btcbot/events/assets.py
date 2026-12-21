"""Which assets and venues a text is about.

Full names match in any case. Tickers match only in capitals, and tickers that
are also ordinary words (LINK, HYPE ...) need a ``$`` or a ``USDT`` pair.
An unrecognised asset stays unrecognised: it is never guessed.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_NAMES: dict[str, str] = {
    "BTC": r"bitcoin",
    "ETH": r"ethereum",
    "SOL": r"solana",
    "XRP": r"ripple|xrp ledger",
    "DOGE": r"dogecoin",
    "BNB": r"binance coin|bnb chain|bnb smart chain",
    "HYPE": r"hyperliquid",
    "SUI": r"sui network|sui foundation",
    "LINK": r"chainlink",
    "LTC": r"litecoin",
}
_WORDLIKE = {"LINK", "HYPE", "SOL", "SUI"}
_VENUES: dict[str, str] = {
    "BYBIT": r"bybit",
    "BINANCE": r"binance(?! coin)",
    "COINBASE": r"coinbase",
    "OKX": r"okx",
    "KRAKEN": r"kraken",
    "BITFINEX": r"bitfinex",
    "BITGET": r"bitget",
    "KUCOIN": r"kucoin",
    "DERIBIT": r"deribit",
    "GEMINI": r"gemini",
    "BITSTAMP": r"bitstamp",
    "UPBIT": r"upbit",
}
_MARKET = re.compile(
    r"(?i)\b(crypto(?:currenc(?:y|ies))?|digital assets?|stablecoins?|tether|usdt|usdc)\b"
)


def _asset_pattern(base: str) -> re.Pattern[str]:
    ticker = rf"\${base}\b|\b{base}[/-]?USDT\b"
    if base not in _WORDLIKE:
        ticker += rf"|\b{base}\b"
    name = _NAMES.get(base)
    return re.compile(ticker + (rf"|\b(?i:{name})\b" if name else ""))


def match_assets(text: str, symbols: Sequence[str]) -> tuple[str, ...]:
    """Universe symbols mentioned in ``text``, in universe order."""
    return tuple(s for s in symbols if _asset_pattern(s.removesuffix("USDT")).search(text))


def match_venues(text: str) -> tuple[str, ...]:
    return tuple(v for v, p in _VENUES.items() if re.search(rf"(?i)\b(?:{p})\b", text))


def mentions_market(text: str) -> bool:
    return _MARKET.search(text) is not None
