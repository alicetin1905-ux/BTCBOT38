"""Exact calculations on one synchronised book (pure functions).

Depth is in USDT (price x size). Basis points are relative to the mid price.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from statistics import median

from btcbot.contracts.common import Side
from btcbot.microstructure.book import BookView, Level

DEPTH_LEVELS = (5, 10, 20)
BPS = Decimal(10_000)


def spread_bps(book: BookView) -> float:
    return float((book.asks[0][0] - book.bids[0][0]) / book.mid * BPS)


def depth_usdt(levels: Sequence[Level], n: int) -> Decimal:
    return sum((p * q for p, q in levels[:n]), Decimal(0))


def imbalance(book: BookView, n: int) -> float:
    """(bid - ask) / (bid + ask) over the top ``n`` levels, in USDT."""
    b, a = depth_usdt(book.bids, n), depth_usdt(book.asks, n)
    return float((b - a) / (b + a))


def concentration(levels: Sequence[Level], n: int) -> float:
    """Share of the top-``n`` depth held by its single largest level."""
    top = [p * q for p, q in levels[:n]]
    return float(max(top) / sum(top))


def band_depth(levels: Sequence[Level], origin: Decimal, band_bps: Decimal) -> float:
    """USDT within ``band_bps`` of ``origin``; never fewer than the best 5 levels, so
    symbols with a coarse tick still have a meaningful figure."""
    limit = origin * band_bps / BPS
    total = Decimal(0)
    for i, (p, q) in enumerate(levels):
        if i >= DEPTH_LEVELS[0] and abs(p - origin) > limit:
            break
        total += p * q
    return float(total)


def median_level(levels: Sequence[Level]) -> Decimal:
    return median(p * q for p, q in levels)


@dataclass(frozen=True, slots=True)
class Fill:
    """A market order walked through the visible book."""

    side: Side
    notional: Decimal
    filled: Decimal  # USDT the visible book can fill
    quantity: Decimal
    levels: int
    average: Decimal | None  # None unless completely filled
    worst: Decimal | None

    @property
    def complete(self) -> bool:
        return self.average is not None


def walk(book: BookView, side: Side, notional: Decimal) -> Fill:
    """Fill ``notional`` USDT against the opposite side, best price first."""
    if notional <= 0:
        raise ValueError("notional must be positive")
    left, qty, used, worst = notional, Decimal(0), 0, Decimal(0)
    for price, size in book.asks if side is Side.BUY else book.bids:
        value = price * size
        used, worst = used + 1, price
        if value >= left:
            qty += left / price
            average = price if used == 1 else notional / qty  # exact on a single level
            return Fill(side, notional, notional, qty, used, average, worst)
        qty += size
        left -= value
    return Fill(side, notional, notional - left, qty, used, None, None)
