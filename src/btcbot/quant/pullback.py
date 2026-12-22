"""Pullback math of spec §9.

LONG:  depth = (H - price) / H * 100, H = highest traded price after the breakout.
SHORT: depth = (price - L) / L * 100, L = lowest traded price after the breakdown.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from btcbot.config.models import PullbackConfig
from btcbot.contracts.common import Direction
from btcbot.quant.series import FloatArray


@dataclass(frozen=True, slots=True)
class Pullback:
    extreme: float  # H (LONG) or L (SHORT)
    turning_price: float  # the worst price after the extreme
    depth_pct: float  # at the last close
    deepest_pct: float  # at the turning price


def depth_pct(direction: Direction, extreme: float, price: float) -> float:
    if extreme <= 0 or price <= 0:
        raise ValueError("prices must be positive")
    diff = extreme - price if direction is Direction.LONG else price - extreme
    return diff / extreme * 100


def measure(
    direction: Direction, high: FloatArray, low: FloatArray, close: FloatArray
) -> Pullback | None:
    """The retracement in the bars after a breakout, oldest first.

    None while there is none: the last bar made the extreme. The order of prices inside
    the bar of the extreme is unknown, so its own low (high) does not count.
    """
    if len(close) == 0:
        return None
    long = direction is Direction.LONG
    k = int(np.argmax(high)) if long else int(np.argmin(low))
    if k == len(close) - 1:
        return None
    extreme = float(high[k] if long else low[k])
    turn = float(np.min(low[k + 1 :]) if long else np.max(high[k + 1 :]))
    return Pullback(
        extreme=extreme,
        turning_price=turn,
        depth_pct=depth_pct(direction, extreme, float(close[-1])),
        deepest_pct=depth_pct(direction, extreme, turn),
    )


def accepted_range(cfg: PullbackConfig, atr_pct: float) -> tuple[float, float]:
    """Allowed depth in percent. ``atr_pct`` is ATR / close as a fraction.

    Volatility can only narrow the configured range. The result is empty (low > high)
    when the market is too quiet or too wild for a pullback of this size.
    """
    lo, hi = float(cfg.min_pct), float(cfg.max_pct)
    if cfg.volatility_aware:
        unit = atr_pct * 100
        lo, hi = max(lo, float(cfg.min_atr) * unit), min(hi, float(cfg.max_atr) * unit)
    return lo, hi
