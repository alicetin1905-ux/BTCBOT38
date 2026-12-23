"""Strategy I: the score of ATLAS on 2H enters its LONG or SHORT zone (RESEARCH_LOG.md, round 6)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from btcbot.contracts.analysis import RegimeLabel as L
from btcbot.contracts.common import Direction, Timeframe
from btcbot.core.time import floor
from btcbot.strategies.atlas_score import LOADED, MIN_CANDLES, Candles, Score, score, vote
from btcbot.strategies.base import Module, Permitted, Setup, Strategy, sign, value
from btcbot.strategies.context import Frame, StrategyContext

CHART = timedelta(hours=2)
HOUR = Timeframe.H1.duration
DAY = timedelta(days=1)


def closed(f: Frame, t: datetime) -> int:
    """How many candles of the frame were closed at ``t``."""
    return f.since(t - f.timeframe.duration + timedelta(microseconds=1))


def chart(f: Frame, n: int) -> Candles:
    return Candles(*(x[max(0, n - LOADED) : n] for x in (f.high, f.low, f.close, f.volume)))


def atlas_at(ctx: StrategyContext, t: datetime) -> Score | None:
    """The score at a 2H close, from the 1H candles and the charts of 30M, 1H and 4H closed by
    then. None with too few candles."""
    hours = ctx.frames[Timeframe.H1]

    def calculate() -> Score | None:
        end = closed(hours, t)
        if end == 0 or hours.opened(end - 1) + HOUR != t:
            return None
        pairs = min(end // 2, LOADED)
        midnight = floor(t - CHART, DAY)  # of the day of the last 2H candle
        first = hours.since(floor(t, DAY) - DAY)  # the pivot is of the last complete day at t
        if pairs < MIN_CANDLES or hours.opened(first) != floor(t, DAY) - DAY:
            return None
        cut = slice(end - 2 * pairs, end)
        two = [x[cut].reshape(-1, 2) for x in (hours.high, hours.low, hours.close, hours.volume)]
        c = Candles(two[0].max(axis=1), two[1].min(axis=1), two[2][:, 1], two[3].sum(axis=1))
        high, low, close = (x[first : first + 24] for x in (hours.high, hours.low, hours.close))
        votes = [
            vote(chart(f, closed(f, t)))
            for f in (ctx.frames[tf] for tf in (Timeframe.M30, Timeframe.H1, Timeframe.H4))
        ]
        yesterday = (float(high.max()), float(low.min()), float(close[-1]))
        return score(c, (t - midnight) // CHART, yesterday, votes)

    return hours.once(f"atlas {t.isoformat()}", calculate)


class Atlas(Strategy):
    id = "atlas"
    title = "ATLAS score on 2H"
    hypothesis = (
        "When many common indicators on 2H together begin to point one way, and the charts of 30M, "
        "1H and 4H do not contradict it, the price tends to go on in that direction for days."
    )
    uses = frozenset({Module.MICROSTRUCTURE, Module.BTC_INFLUENCE})
    permitted = Permitted(
        long=frozenset(L) - {L.BEAR_TREND},
        short=frozenset(L) - {L.BULL_TREND},
        blocked=frozenset({L.EVENT_DRIVEN}),
    )
    needs_room = False
    exact_stop = True

    @property
    def version(self) -> str:
        return self.cfg.strategies.atlas.version

    @property
    def settings(self) -> dict[str, Any]:
        return self.cfg.strategies.atlas.model_dump(mode="json")

    @property
    def max_stop_atr(self) -> float:
        return float(self.cfg.strategies.atlas.max_stop_atr)

    def find(self, ctx: StrategyContext, d: Direction) -> Setup | str:
        c, s, f = self.cfg.strategies.atlas, sign(d), ctx.frames[self.tf_trend]
        t = floor(f.closed_at, CHART)
        now, before = atlas_at(ctx, t), atlas_at(ctx, t - CHART)
        spread = value(f, "atr")
        if now is None or before is None or spread is None:
            return "the ATLAS score is undefined (warm-up)"
        if s * now.total < c.min_score:
            return f"the ATLAS score is {now.total:+d}"
        if s * before.total >= c.min_score:
            return "the ATLAS score was there earlier: the entry has been missed"
        # Valid until the next 2H candle closes, so one confirmed 5M bar is enough.
        weak = self.confirmed(ctx.frames[self.tf_entry], d)
        if weak:
            return weak
        close = float(f.close[closed(f, t) - 1])
        stop = close - s * float(c.stop_atr) * now.atr
        line = abs(now.line)
        if s * now.line > 0 and s * (close - line) > 0:
            stop = min(stop, line) if s > 0 else max(stop, line)
        groups = ", ".join(f"{k} {100 * v:+.0f}" for k, v in now.groups.items())
        return Setup(
            setup_id=f"atlas {ctx.symbol} {d.value} {t.isoformat()}",
            kind=None,
            level=None,
            level_timeframe=None,
            anchor=stop + s * float(self.common.stop_buffer_atr) * spread,  # exactly that of ATLAS
            frame=f,
            invalidation=f"a trade through {stop:g}, the stop of ATLAS",
            evidence=(
                f"ATLAS score {now.total:+d} at the 2H close of {t.isoformat()}, "
                f"{before.total:+d} before",
                f"{groups}; other charts x{now.trim:.2f}",
            ),
        )
