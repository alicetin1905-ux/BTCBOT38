"""Strategy B: trend following on aligned timeframes, entered at the moving average."""

from __future__ import annotations

from typing import Any

import numpy as np

from btcbot.contracts.analysis import RegimeLabel as L
from btcbot.contracts.common import Direction
from btcbot.strategies.base import (
    Module,
    Permitted,
    Setup,
    Strategy,
    adverse,
    bias_of,
    sign,
    value,
    worst,
)
from btcbot.strategies.context import Frame, StrategyContext


def averages_aligned(f: Frame, d: Direction) -> bool | None:
    """Close and fast EMA on the right side of the slow EMA; None during warm-up."""
    fast, slow = value(f, "ema_fast"), value(f, "ema_slow")
    if fast is None or slow is None:
        return None
    return sign(d) * (fast - slow) > 0 and sign(d) * (float(f.close[-1]) - slow) > 0


class TrendFollowing(Strategy):
    id = "trend"
    title = "Trend following"
    hypothesis = (
        "In a trend that structure and moving averages confirm on 4H, 1H and 30M, a return to the "
        "fast average that is bought (sold) again is followed by continuation."
    )
    uses = frozenset({Module.MICROSTRUCTURE, Module.BTC_INFLUENCE, Module.SMC})
    permitted = Permitted(
        long=frozenset({L.BULL_TREND}),
        short=frozenset({L.BEAR_TREND}),
        blocked=frozenset({L.EVENT_DRIVEN, L.TREND_EXHAUSTION}),
    )

    @property
    def version(self) -> str:
        return self.cfg.strategies.trend.version

    @property
    def settings(self) -> dict[str, Any]:
        return self.cfg.strategies.trend.model_dump(mode="json")

    def find(self, ctx: StrategyContext, d: Direction) -> Setup | str:
        c, s = self.cfg.strategies.trend, sign(d)
        t, f = ctx.frames[self.tf_trend], ctx.frames[self.tf_setup]
        m, e = ctx.frames[self.tf_momentum], ctx.frames[self.tf_entry]
        if t.trend is not bias_of(d):
            return f"1H structure is {t.trend.value}"
        for x, name in ((t, "1H"), (f, "30M")):
            aligned = averages_aligned(x, d)
            if aligned is None:
                return f"{name} moving averages undefined (warm-up)"
            if not aligned:
                return f"{name} moving averages are not aligned"
        long_average = value(t, "ema_trend")
        if long_average is None or s * (float(t.close[-1]) - long_average) <= 0:
            return "1H close is not beyond the long moving average"
        if f.trend is bias_of(Direction.SHORT if d is Direction.LONG else Direction.LONG):
            return f"30M structure is {f.trend.value}"
        rsi = value(t, "rsi")
        strength = None if rsi is None else rsi if d is Direction.LONG else 100 - rsi
        if strength is None or not float(c.rsi_min) <= strength <= float(c.rsi_max):
            return "1H RSI outside the permitted range"

        fast = f.ind("ema_fast")
        touching = s * (adverse(f, d) - fast) <= 0
        recent = np.flatnonzero(touching[-c.touch_bars :])
        if len(recent) == 0:
            return "no return to the 30M average"
        if s * float(f.close[-1] - fast[-1]) <= 0:
            return "the 30M close is not back beyond the average"
        k = len(f) - min(c.touch_bars, len(f)) + int(recent[-1])
        while k > 0 and touching[k - 1]:
            k -= 1
        now, before = value(m, "macd_hist"), value(m, "macd_hist", -2)
        if now is None or before is None or s * (now - before) <= 0:
            return "15M momentum does not turn in the trade direction"
        weak = self.confirmed(e, d)
        if weak:
            return weak
        # The low since the touch, including the part of the 30M bar that is still open.
        lows = [float(x) for x in adverse(f, d)[k:]]
        lows += [float(x) for x in adverse(e, d)[e.since(f.closed_at) :]]
        turn = worst(d, lows)
        return Setup(
            setup_id=f"trend {ctx.symbol} {d.value} {f.opened(k).isoformat()}",
            kind=None,
            level=None,
            level_timeframe=None,
            anchor=turn,
            frame=f,
            invalidation=f"a trade through {turn:g}, the low point of the retracement",
            evidence=(
                "4H regime, 1H structure and 1H and 30M averages aligned",
                f"30M retracement to the fast average since {f.opened(k).isoformat()}",
                f"1H RSI {rsi:.1f}, 15M MACD histogram {before:+.4g} -> {now:+.4g}",
            ),
        )
