"""Strategy H: a coin that has not followed a strong candle of Bitcoin yet (RESEARCH_LOG.md)."""

from __future__ import annotations

from typing import Any

from btcbot.contracts.analysis import RegimeLabel as L
from btcbot.contracts.common import Direction
from btcbot.strategies.base import Module, Permitted, Setup, Strategy, sign, value
from btcbot.strategies.context import Frame, StrategyContext


def last_move(f: Frame) -> float | None:
    """Close to close of the last candle, in ATR of the candle before it. None in warm-up."""
    if len(f) < 2:
        return None
    atr = value(f, "atr", -2)
    return (float(f.close[-1]) - float(f.close[-2])) / atr if atr else None


class Follow(Strategy):
    id = "follow"
    title = "Following Bitcoin late"
    hypothesis = (
        "After a strong 1H candle of Bitcoin a coin that has moved less than half as far, in its "
        "own ATR, tends to catch up in the same direction."
    )
    uses = frozenset({Module.MICROSTRUCTURE, Module.BTC_INFLUENCE})
    permitted = Permitted(
        long=frozenset(L) - {L.BEAR_TREND},
        short=frozenset(L) - {L.BULL_TREND},
        blocked=frozenset({L.EVENT_DRIVEN}),
    )
    needs_room = False

    @property
    def version(self) -> str:
        return self.cfg.strategies.follow.version

    @property
    def settings(self) -> dict[str, Any]:
        return self.cfg.strategies.follow.model_dump(mode="json")

    def find(self, ctx: StrategyContext, d: Direction) -> Setup | str:
        c, s = self.cfg.strategies.follow, sign(d)
        f, btc = ctx.frames[self.tf_trend], ctx.leader
        if btc is None:
            return "this is Bitcoin itself, or its 1H candles are missing"
        if btc.closed_at != f.closed_at:
            return "the last 1H candles of Bitcoin and the coin are not of the same hour"
        theirs, ours, atr = last_move(btc), last_move(f), value(f, "atr")
        if theirs is None or ours is None or atr is None:
            return "ATR undefined (warm-up)"
        if s * theirs <= float(c.min_btc_atr):
            return f"the last 1H candle of Bitcoin moved {s * theirs:+.2f} ATR this way"
        if not 0 < s * ours < float(c.max_share) * s * theirs:
            return f"the coin moved {s * ours:+.2f} ATR: against Bitcoin, or it has followed"
        # Valid until the next 1H candle closes, so one confirmed 5M bar is enough.
        weak = self.confirmed(ctx.frames[self.tf_entry], d)
        if weak:
            return weak
        close = float(f.close[-1])
        anchor = close - s * float(c.stop_atr) * atr
        return Setup(
            setup_id=f"follow {ctx.symbol} {d.value} {f.closed_at.isoformat()}",
            kind=None,
            level=None,
            level_timeframe=None,
            anchor=anchor,
            frame=f,
            invalidation=f"a trade through {anchor:g}, {c.stop_atr} ATR from the 1H close",
            evidence=(
                f"Bitcoin moved {theirs:+.2f} ATR in the 1H candle until {f.closed_at.isoformat()}",
                f"the coin moved {ours:+.2f} ATR of its own in the same candle",
            ),
        )
