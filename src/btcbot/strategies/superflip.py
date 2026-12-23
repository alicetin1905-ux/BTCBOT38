"""Strategy F: a turn of Supertrend on 1H on the right side of EMA 200 (RESEARCH_LOG.md)."""

from __future__ import annotations

from typing import Any

import numpy as np

from btcbot.contracts.analysis import RegimeLabel as L
from btcbot.contracts.common import Direction
from btcbot.quant.indicators import atr
from btcbot.quant.series import FloatArray
from btcbot.strategies.base import Module, Permitted, Setup, Strategy, sign, value
from btcbot.strategies.context import StrategyContext


def supertrend(
    high: FloatArray, low: FloatArray, close: FloatArray, n: int, factor: float
) -> FloatArray:
    """+1 above the trailing line, -1 below it, NaN during warm-up. The line lies ``factor`` ATR
    from the middle of a bar and only moves towards the price until a close passes it."""
    out = np.full(len(close), np.nan)
    if len(close) <= n:
        return out
    width, middle = factor * atr(high, low, close, n), (high + low) / 2
    first = int(np.flatnonzero(np.isfinite(width))[0])
    below, above, side = middle[first] - width[first], middle[first] + width[first], 1.0
    for i in range(first + 1, len(close)):
        side = 1.0 if close[i] > above else -1.0 if close[i] < below else side
        lower, upper = middle[i] - width[i], middle[i] + width[i]
        below = max(lower, below) if close[i - 1] > below else lower
        above = min(upper, above) if close[i - 1] < above else upper
        out[i] = side
    return out


class SuperFlip(Strategy):
    id = "superflip"
    title = "Supertrend flip"
    hypothesis = (
        "When Supertrend on 1H turns in the direction of the long moving average, the move tends "
        "to go on for a day or more."
    )
    uses = frozenset({Module.MICROSTRUCTURE, Module.BTC_INFLUENCE})
    permitted = Permitted(
        long=frozenset(L) - {L.BEAR_TREND},
        short=frozenset(L) - {L.BULL_TREND},
        blocked=frozenset({L.EVENT_DRIVEN}),
    )
    needs_room = False  # the stop is wider than the distance between most 1H and 30M levels

    @property
    def version(self) -> str:
        return self.cfg.strategies.superflip.version

    @property
    def settings(self) -> dict[str, Any]:
        return self.cfg.strategies.superflip.model_dump(mode="json")

    def find(self, ctx: StrategyContext, d: Direction) -> Setup | str:
        c, s, f = self.cfg.strategies.superflip, sign(d), ctx.frames[self.tf_trend]
        n, factor = c.atr_bars, float(c.factor)
        side = f.derived(
            f"supertrend {n} {factor}", lambda h, lo, x: supertrend(h, lo, x, n, factor)
        )
        if len(side) < 2 or not np.isfinite(side[-2]):
            return "Supertrend undefined (warm-up)"
        if side[-1] != s:
            return "Supertrend is on the other side"
        if side[-2] == s:
            return "Supertrend turned earlier: the entry has been missed"
        average, spread, close = value(f, "ema_trend"), value(f, "atr"), float(f.close[-1])
        if average is None or spread is None:
            return "1H moving average or ATR undefined (warm-up)"
        if s * (close - average) <= 0:
            return "1H close is on the wrong side of the long moving average"
        # Valid until the next 1H candle closes, so one confirmed 5M bar is enough.
        weak = self.confirmed(ctx.frames[self.tf_entry], d)
        if weak:
            return weak
        anchor = close - s * float(c.stop_atr) * spread
        return Setup(
            setup_id=f"superflip {ctx.symbol} {d.value} {f.closed_at.isoformat()}",
            kind=None,
            level=None,
            level_timeframe=None,
            anchor=anchor,
            frame=f,
            invalidation=f"a trade through {anchor:g}, {c.stop_atr} ATR from the 1H close",
            evidence=(
                f"Supertrend {n}/{c.factor} turned at the 1H close of {f.closed_at.isoformat()}",
                f"1H close {close:g}, long moving average {average:g}",
            ),
        )
