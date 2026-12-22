"""What the market did around an event, compared with what was expected (spec §16).

Expectations come only from earlier events whose reaction was already known
when this event happened. Results are reported; they never change a risk setting.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from statistics import median

import numpy as np

from btcbot.config.models import EventConfig
from btcbot.contracts.events import (
    EventReaction,
    MarketConditions,
    NewsEvent,
)
from btcbot.quant.series import Bars

#: Not measurable yet; listed on every reaction instead of estimated.
_NO_STRATEGY = "strategy performance: no strategies or trades exist before Phases 8-11"


def _mean_range_pct(b: Bars, start: int, stop: int) -> float:
    """Mean true range as a fraction of price over bars ``[start, stop)``; needs bar start-1."""
    prev = b.close[start - 1 : stop - 1]
    high = np.maximum(b.high[start:stop], prev)
    low = np.minimum(b.low[start:stop], prev)
    return float(np.mean((high - low) / prev))


def event_time(e: NewsEvent) -> datetime:
    """When the market could first react: the scheduled start, else the publication."""
    return e.event_at or e.published_at


def volatility_ratio(
    b: Bars, before: datetime, t: datetime, cfg: EventConfig, recent: int = 3
) -> float | None:
    """Range of the last ``recent`` closed bars at ``t`` over the normal range before ``before``."""
    last, base = b.closed_by(t), b.closed_by(before)
    n = cfg.reaction_baseline_bars
    if last < recent + 1 or base < n + 1 or t - b.close_time(last - 1) >= b.timeframe.duration:
        return None
    if b.segment_of(base - n - 1) != b.segment_of(last - 1):
        return None  # a gap: the comparison would span missing data
    normal = _mean_range_pct(b, base - n, base)
    return _mean_range_pct(b, last - recent, last) / normal if normal > 0 else None


def expected_volatility(
    e: NewsEvent, symbol: str, history: Sequence[EventReaction], cfg: EventConfig
) -> tuple[float | None, int]:
    """Median ratio of earlier events of the same kind, known before this event."""
    at = event_time(e)
    same = [
        r.volatility_ratio
        for r in history
        if r.symbol == symbol
        and r.known_at <= at
        and r.event_id != e.event_id
        and r.category is e.category
        and r.macro_kind is e.macro_kind
    ]
    return (median(same) if len(same) >= cfg.reaction_min_samples else None), len(same)


def measure_reaction(
    e: NewsEvent,
    b: Bars,
    t: datetime,
    history: Sequence[EventReaction],
    cfg: EventConfig,
    before: MarketConditions | None = None,
    after: MarketConditions | None = None,
) -> EventReaction | str:
    """The reaction as known at ``t``, or the reason it cannot be measured (yet)."""
    at = event_time(e)
    first, n, base = b.closed_by(at), cfg.reaction_bars, cfg.reaction_baseline_bars
    if e.retrieved_at > t:
        return "the event is not known yet"
    if first + n > len(b) or b.close_time(first + n - 1) > t:
        return "the bars after the event have not closed yet"
    if first < base + 1:
        return "not enough history before the event"
    if b.segment_of(first - base - 1) != b.segment_of(first + n - 1):
        return "a gap in the candles around the event"
    if b.open_time[first] > at:
        return "no candle at the time of the event"
    ref = float(b.close[first - 1])
    normal = _mean_range_pct(b, first - base, first)
    if normal <= 0:
        return "no price movement before the event to compare with"
    high, low = float(b.high[first : first + n].max()), float(b.low[first : first + n].min())
    expected, samples = expected_volatility(e, b.symbol, history, cfg)
    missing = [_NO_STRATEGY]
    if expected is None:
        missing.insert(0, f"expected volatility: {samples} earlier events of this kind")

    def ratio(name: str) -> float | None:
        ok = before is not None and after is not None and before.as_of <= at < after.as_of <= t
        x, y = (getattr(before, name), getattr(after, name)) if ok else (None, None)
        if not x or y is None:
            missing.append(f"{name.removesuffix('_ratio')}: not recorded around the event")
            return None
        return float(y / x)

    return EventReaction(
        event_id=e.event_id,
        symbol=b.symbol,
        category=e.category,
        macro_kind=e.macro_kind,
        expected_impact=e.expected_impact,
        event_at=at,
        known_at=max(b.close_time(first + n - 1), e.retrieved_at),
        return_pct=100 * (float(b.close[first + n - 1]) / ref - 1),
        max_move_pct=100 * max(high / ref - 1, 1 - low / ref, 0.0),
        volatility_ratio=_mean_range_pct(b, first, first + n) / normal,
        expected_volatility_ratio=expected,
        expected_from_samples=samples,
        spread_ratio=ratio("spread_ratio"),
        depth_ratio=ratio("depth_ratio"),
        unavailable=tuple(missing),
    )
