"""Strategy E: the direction of the last weeks, followed with a wide stop (RESEARCH_LOG.md)."""

from __future__ import annotations

from typing import Any

from btcbot.contracts.analysis import RegimeLabel as L
from btcbot.contracts.common import Direction
from btcbot.strategies.base import Module, Permitted, Setup, Strategy, sign, value
from btcbot.strategies.context import Frame, StrategyContext


def drifting(f: Frame, d: Direction, bars: int, k: int = -1) -> bool | None:
    """Whether the price moved in direction ``d`` over ``bars`` candles and over the last
    quarter of them, as seen at bar ``k`` (negative). None without enough candles."""
    if len(f) + k < bars:
        return None
    now = float(f.close[k])
    return all(sign(d) * (now - float(f.close[k - n])) > 0 for n in (bars, bars // 4))


class Drift(Strategy):
    id = "drift"
    title = "Multi-week drift"
    hypothesis = (
        "When the return of the last four weeks and that of the last week point the same way, the "
        "price tends to go on in that direction for days."
    )
    uses = frozenset({Module.MICROSTRUCTURE, Module.BTC_INFLUENCE})
    permitted = Permitted(
        long=frozenset(L) - {L.BEAR_TREND},
        short=frozenset(L) - {L.BULL_TREND},
        blocked=frozenset({L.EVENT_DRIVEN}),
    )
    #: Levels of the 1H and 30M charts lie within its stop distance and say nothing about days.
    needs_room = False

    @property
    def version(self) -> str:
        return self.cfg.strategies.drift.version

    @property
    def settings(self) -> dict[str, Any]:
        return self.cfg.strategies.drift.model_dump(mode="json")

    def find(self, ctx: StrategyContext, d: Direction) -> Setup | str:
        c, s = self.cfg.strategies.drift, sign(d)
        f = ctx.frames[self.tf_regime]
        now, before = drifting(f, d, c.lookback_bars), drifting(f, d, c.lookback_bars, -2)
        if now is None or before is None:
            return f"fewer than {c.lookback_bars + 2} 4H candles"
        if not now:
            return "the returns of the last weeks do not point this way"
        if before:
            return "the drift started earlier: the entry has been missed"
        atr = value(f, "atr")
        if atr is None:
            return "ATR undefined (warm-up)"
        # Valid until the next 4H candle closes, so one confirmed 5M bar is enough.
        weak = self.confirmed(ctx.frames[self.tf_entry], d)
        if weak:
            return weak
        close = float(f.close[-1])
        anchor = close - s * float(c.stop_atr) * atr
        n = c.lookback_bars
        month, week = (close / float(f.close[-1 - k]) - 1 for k in (n, n // 4))
        return Setup(
            setup_id=f"drift {ctx.symbol} {d.value} {f.closed_at.isoformat()}",
            kind=None,
            level=None,
            level_timeframe=None,
            anchor=anchor,
            frame=f,
            invalidation=f"a trade through {anchor:g}, {c.stop_atr} ATR from the 4H close",
            evidence=(
                f"return over {n} 4H candles {month:+.1%}, over the last quarter {week:+.1%}",
                f"both point this way since the 4H close at {f.closed_at.isoformat()}",
            ),
        )
