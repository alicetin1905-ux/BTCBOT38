"""Strategy A: breakout of a daily or intraday extreme, entered on the pullback (§9)."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Any

import numpy as np

from btcbot.contracts.analysis import RegimeLabel as L
from btcbot.contracts.analysis import SetupKind
from btcbot.contracts.common import Direction
from btcbot.quant.pullback import accepted_range, measure
from btcbot.quant.zones import dec
from btcbot.strategies.base import (
    Module,
    Permitted,
    Setup,
    Strategy,
    adverse,
    favourable,
    sign,
    value,
    worst,
)
from btcbot.strategies.context import Frame, StrategyContext

_DAY = timedelta(days=1)


class Breakout(Strategy):
    id = "breakout"
    title = "Breakout"
    hypothesis = (
        "After a close beyond the previous day's or a standing intraday extreme on high volume, "
        "a shallow pullback that holds the level is followed by continuation."
    )
    uses = frozenset(
        {Module.VOLUME, Module.MICROSTRUCTURE, Module.BTC_INFLUENCE, Module.PULLBACK, Module.SMC}
    )
    permitted = Permitted(
        long=frozenset({L.BULL_TREND, L.RANGE}),
        short=frozenset({L.BEAR_TREND, L.RANGE}),
        blocked=frozenset({L.EVENT_DRIVEN, L.TREND_EXHAUSTION}),
    )

    @property
    def version(self) -> str:
        return self.cfg.strategies.breakout.version

    @property
    def settings(self) -> dict[str, Any]:
        return self.cfg.strategies.breakout.model_dump(mode="json")

    def find(self, ctx: StrategyContext, d: Direction) -> Setup | str:
        c, s = self.cfg.strategies.breakout, sign(d)
        m, e = ctx.frames[self.tf_momentum], ctx.frames[self.tf_entry]
        hit = self._last_breakout(m, d, timedelta(minutes=c.max_age_minutes))
        if hit is None:
            return "no close beyond a daily or intraday extreme"
        j, name, level, day = hit
        confirmed_at = m.opened(j) + m.timeframe.duration
        if self.on(Module.VOLUME):
            rv = value(m, "relative_volume", j)
            if rv is None or rv < float(c.min_relative_volume):
                return f"breakout volume {rv or 0:.2f} < {c.min_relative_volume}"
        atr = value(m, "atr", j - 1)
        body = s * float(m.close[j] - m.open[j])
        if atr is None or atr <= 0 or body / atr < float(c.min_body_atr):
            return "breakout bar without displacement"
        mom, hist = value(m, "momentum"), value(m, "macd_hist")
        if mom is None or hist is None or s * mom <= 0 or s * hist <= 0:
            return "momentum is deteriorating"

        evidence = [
            f"15M close beyond the {name} {level:g} at {confirmed_at.isoformat()}",
            f"breakout body {body / atr:.2f} ATR",
            f"momentum {mom:+.4f}, MACD histogram {hist:+.4g}",
        ]
        if self.on(Module.PULLBACK):
            found = self._pulled_back(e, d, e.since(confirmed_at), level)
            if isinstance(found, str):
                return found
            anchor, note = worst(d, (level, found[0])), found[1]
            evidence.append(note)
        else:
            if ctx.closed_at != confirmed_at:
                return "the breakout entry has been missed"
            anchor = worst(d, (level, float(adverse(m, d)[j])))
        weak = self.confirmed(e, d)
        if weak:
            return weak
        return Setup(
            setup_id=f"breakout {ctx.symbol} {d.value} {name} {level} {day.date()}",
            kind=SetupKind.PULLBACK if self.on(Module.PULLBACK) else SetupKind.BREAKOUT,
            level=dec(level),
            level_timeframe=m.timeframe,
            anchor=anchor,
            frame=m,
            invalidation=f"a 5M close back through {level:g}, or the stop",
            evidence=tuple(evidence),
        )

    def _last_breakout(
        self, m: Frame, d: Direction, max_age: timedelta
    ) -> tuple[int, str, float, datetime] | None:
        """(bar, level name, level, UTC day) of the newest close through a level."""
        s, n = sign(d), len(m)
        side, step = favourable(m, d), m.timeframe.duration
        best = np.max if d is Direction.LONG else np.min
        arg = np.argmax if d is Direction.LONG else np.argmin
        word = "high" if d is Direction.LONG else "low"
        age = timedelta(minutes=self.cfg.strategies.breakout.min_level_age_minutes)
        first = max(1, m.since(m.closed_at - max_age))
        for j in range(n - 1, first - 1, -1):
            now, before = float(m.close[j]), float(m.close[j - 1])
            if s * (now - before) <= 0:
                continue
            opened = m.opened(j)
            day = datetime.combine(opened.astimezone(UTC).date(), time(), UTC)
            a, b = m.since(day - _DAY), m.since(day)
            if a < b and m.opened(a) == day - _DAY:  # the whole previous day is there
                level = float(best(side[a:b]))
                if s * (now - level) > 0 >= s * (before - level):
                    return j, f"previous day {word}", level, day
            if b < j and m.opened(b) == day:
                k = b + int(arg(side[b:j]))
                level = float(side[k])
                stood = opened - (m.opened(k) + step)
                if stood >= age and s * (now - level) > 0 >= s * (before - level):
                    return j, f"intraday {word}", level, day
        return None

    def _pulled_back(
        self, e: Frame, d: Direction, start: int, level: float
    ) -> tuple[float, str] | str:
        """(turning price, evidence) of a valid pullback, or why there is none."""
        if start >= len(e):
            return "waiting for a pullback"
        after = e.close[start:]
        if np.any(sign(d) * (after - level) <= 0):
            return "the pullback closed back through the level"
        p = measure(d, e.high[start:], e.low[start:], after)
        if p is None:
            return "waiting for a pullback"
        atr_pct = value(e, "atr_pct")
        if atr_pct is None:
            return "ATR undefined (warm-up)"
        lo, hi = accepted_range(self.cfg.pullback, atr_pct)
        if lo > hi:
            return f"volatility leaves no valid pullback range (5M ATR {atr_pct:.2%})"
        if p.deepest_pct > hi:
            return f"pullback of {p.deepest_pct:.2f}% is deeper than {hi:.2f}%"
        if p.depth_pct < lo:
            return f"pullback of {p.depth_pct:.2f}% is smaller than {lo:.2f}%"
        note = f"pullback {p.depth_pct:.2f}% from {p.extreme:g} (allowed {lo:.2f}-{hi:.2f}%)"
        return p.turning_price, note
