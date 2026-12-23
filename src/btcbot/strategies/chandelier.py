"""Strategy G: a turn of the Chandelier Exit on 4H, on the right side of ZLSMA (RESEARCH_LOG.md)."""

from __future__ import annotations

from typing import Any

import numpy as np

from btcbot.contracts.analysis import RegimeLabel as L
from btcbot.contracts.common import Direction
from btcbot.quant.indicators import atr
from btcbot.quant.series import Bars, FloatArray
from btcbot.strategies.base import Module, Permitted, Setup, Strategy, sign, value
from btcbot.strategies.context import StrategyContext


def chandelier(
    high: FloatArray, low: FloatArray, close: FloatArray, n: int, factor: float
) -> FloatArray:
    """The active line of the Chandelier Exit (everget, on closes): positive while it trails below
    the price (LONG), negative while it trails above (SHORT), NaN during warm-up."""
    out = np.full(len(close), np.nan)
    if len(close) <= n:
        return out
    width = factor * atr(high, low, close, n)
    first = max(n - 1, int(np.flatnonzero(np.isfinite(width))[0]))
    below = float(close[first - n + 1 : first + 1].max() - width[first])
    above = float(close[first - n + 1 : first + 1].min() + width[first])
    side = 1
    for i in range(first + 1, len(close)):
        side = 1 if close[i] > above else -1 if close[i] < below else side
        recent = close[i - n + 1 : i + 1]
        lower, upper = float(recent.max() - width[i]), float(recent.min() + width[i])
        below = max(lower, below) if close[i - 1] > below else lower
        above = min(upper, above) if close[i - 1] < above else upper
        out[i] = below if side > 0 else -above
    return out


def zlsma(close: FloatArray, n: int) -> FloatArray:
    """Zero-lag least squares moving average: twice the end of the regression line over ``n``
    closes, minus the end of the regression line over those values."""

    def line(x: FloatArray) -> FloatArray:
        out = np.full(len(x), np.nan)
        if len(x) >= n:
            k = np.arange(n) - (n - 1) / 2
            weights = 1 / n + k * k[-1] / (k @ k)
            out[n - 1 :] = np.lib.stride_tricks.sliding_window_view(x, n) @ weights
        return out

    once = line(close)
    return 2 * once - line(once)


class Chandelier(Strategy):
    id = "chandelier"
    title = "Chandelier Exit with ZLSMA"
    hypothesis = (
        "A turn of the Chandelier Exit on 4H that the ZLSMA confirms starts moves that last for "
        "days; the line itself ends the trade, so large moves are not cut short."
    )
    uses = frozenset({Module.MICROSTRUCTURE, Module.BTC_INFLUENCE})
    permitted = Permitted(
        long=frozenset(L) - {L.BEAR_TREND},
        short=frozenset(L) - {L.BULL_TREND},
        blocked=frozenset({L.EVENT_DRIVEN}),
    )
    needs_room = False
    trails = True
    exact_stop = True

    @property
    def version(self) -> str:
        return self.cfg.strategies.chandelier.version

    @property
    def settings(self) -> dict[str, Any]:
        return self.cfg.strategies.chandelier.model_dump(mode="json")

    @property
    def max_stop_atr(self) -> float:
        return float(self.cfg.strategies.chandelier.max_stop_atr)

    def exit_line(self, bars: Bars) -> FloatArray:
        c, out = self.cfg.strategies.chandelier, np.full(len(bars), np.nan)
        for x in bars.segments:
            k = slice(x.start, x.stop)
            out[k] = chandelier(
                bars.high[k], bars.low[k], bars.close[k], c.atr_bars, float(c.factor)
            )
        return out

    def line(self, ctx: StrategyContext) -> FloatArray:
        c, f = self.cfg.strategies.chandelier, ctx.frames[self.tf_regime]
        n, factor = c.atr_bars, float(c.factor)
        return f.derived(
            f"chandelier {n} {factor}", lambda h, lo, x: chandelier(h, lo, x, n, factor)
        )

    def find(self, ctx: StrategyContext, d: Direction) -> Setup | str:
        c, s, f = self.cfg.strategies.chandelier, sign(d), ctx.frames[self.tf_regime]
        line, close = self.line(ctx), float(f.close[-1])
        average = f.derived(f"zlsma {c.zlsma_bars}", lambda h, lo, x: zlsma(x, c.zlsma_bars))
        spread = value(f, "atr")
        if len(line) < 2 or not np.isfinite([line[-2], average[-1]]).all() or spread is None:
            return "Chandelier Exit or ZLSMA undefined (warm-up)"
        if s * line[-1] <= 0:
            return "the Chandelier Exit is on the other side"
        if s * line[-2] > 0:
            return "the Chandelier Exit turned earlier: the entry has been missed"
        if s * (close - average[-1]) <= 0:
            return "4H close is on the wrong side of the ZLSMA"
        # Valid until the next 4H candle closes, so one confirmed 5M bar is enough.
        weak = self.confirmed(ctx.frames[self.tf_entry], d)
        if weak:
            return weak
        stop = abs(float(line[-1]))
        return Setup(
            setup_id=f"chandelier {ctx.symbol} {d.value} {f.closed_at.isoformat()}",
            kind=None,
            level=None,
            level_timeframe=None,
            anchor=stop + s * float(self.common.stop_buffer_atr) * spread,  # the stop is the line
            frame=f,
            invalidation=f"a trade through the Chandelier line, now {stop:g}",
            evidence=(
                f"Chandelier Exit {c.atr_bars}/{c.factor} turned at the 4H close of "
                f"{f.closed_at.isoformat()}",
                f"4H close {close:g}, ZLSMA {c.zlsma_bars} {average[-1]:g}",
            ),
        )
