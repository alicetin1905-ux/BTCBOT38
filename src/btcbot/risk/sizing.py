"""Position size (RISK_SPECIFICATION.md section 4). Exact decimals, always rounded down."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from btcbot.config.models import AppConfig
from btcbot.contracts.common import Direction

ONE, BPS = Decimal(1), Decimal(10_000)


def sign(d: Direction) -> int:
    return 1 if d is Direction.LONG else -1


def floor_to(x: Decimal, step: Decimal) -> Decimal:
    return (x / step).to_integral_value(ROUND_FLOOR) * step


def ceil_to(x: Decimal, step: Decimal) -> Decimal:
    return (x / step).to_integral_value(ROUND_CEILING) * step


@dataclass(frozen=True, slots=True)
class Costs:
    """Fractions. Sizing assumes the worse taker fee, also for limit orders."""

    fee: Decimal
    slippage: Decimal
    reserve: Decimal  # for funding, of the position value

    @staticmethod
    def of(cfg: AppConfig, slippage_bps: Decimal | None = None) -> Costs:
        """A measured slippage counts when it is worse than the configured minimum."""
        bps = max(cfg.costs.base_slippage_bps, slippage_bps or Decimal(0))
        fee = cfg.costs.taker_fee_pct / 100
        return Costs(fee, bps / BPS, cfg.paper.funding_reserve_pct / 100)

    def entry(self, d: Direction, price: Decimal) -> Decimal:
        return price * (ONE + sign(d) * self.slippage)

    def exit(self, d: Direction, price: Decimal) -> Decimal:
        return price * (ONE - sign(d) * self.slippage)


def loss_per_unit(d: Direction, fill: Decimal, stop: Decimal, c: Costs) -> Decimal:
    """What one unit loses if the stop is hit: distance, slippage, two fees, funding reserve."""
    out = c.exit(d, stop)
    return sign(d) * (fill - out) + c.fee * (fill + out) + c.reserve * fill


def largest(limit: Decimal, per_unit: Decimal, step: Decimal) -> Decimal:
    """The largest multiple of ``step`` that costs at most ``limit``."""
    if limit <= 0:
        return Decimal(0)
    q = floor_to(limit / per_unit, step)
    return q - step if q * per_unit > limit else q  # the division itself can round up


def split(
    quantity: Decimal, fractions: tuple[Decimal, Decimal, Decimal], step: Decimal
) -> tuple[Decimal, Decimal, Decimal]:
    """The quantity per take-profit. The last one takes what rounding leaves."""
    a, b = (floor_to(quantity * f, step) for f in fractions[:2])
    return a, b, quantity - a - b


def liquidation_distance(leverage: Decimal, maintenance_pct: Decimal) -> Decimal:
    """Approximate adverse move, as a fraction of the entry, at which the margin is gone."""
    return ONE / leverage - maintenance_pct / 100
