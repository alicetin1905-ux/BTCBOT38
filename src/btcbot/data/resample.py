"""Exact OHLCV aggregation of lower-timeframe bars into higher timeframes.

open = first bar's open, close = last bar's close, high = max, low = min,
volume/turnover = sums. A target bar is emitted only when its whole window
lies inside ``covered_until`` **and** every source bar of the window is
present: a window with a missing bar is undetermined and is skipped, never
built from part of its data.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import Candle
from btcbot.data.bybit_parse import floor_time


def _total(values: Sequence[Decimal | None]) -> Decimal | None:
    """Unknown as soon as one part is unknown."""
    known = [v for v in values if v is not None]
    return sum(known, Decimal(0)) if len(known) == len(values) else None


def resample(
    candles: Sequence[Candle], target: Timeframe, covered_until: datetime, ingest_ts: datetime
) -> list[Candle]:
    if not candles:
        return []
    base = candles[0]
    if target.duration <= base.timeframe.duration:
        raise ValueError("target timeframe must be larger than the source timeframe")
    if target.duration % base.timeframe.duration:
        raise ValueError("target timeframe must be a multiple of the source timeframe")
    if any(
        c.symbol != base.symbol or c.timeframe != base.timeframe or c.source != base.source
        for c in candles
    ):
        raise ValueError("resample expects one symbol, timeframe and source")
    if any(not c.confirmed for c in candles):
        raise ValueError("only confirmed bars can be resampled")
    ordered = sorted(candles, key=lambda c: c.open_time)
    if len({c.open_time for c in ordered}) != len(ordered):
        raise ValueError("duplicate bars in resample input")

    groups: dict[datetime, list[Candle]] = {}
    for c in ordered:
        groups.setdefault(floor_time(c.open_time, target.duration), []).append(c)
    per_window = target.duration // base.timeframe.duration
    out = []
    for start, group in groups.items():
        end = start + target.duration
        if end > covered_until or len(group) != per_window:
            continue
        out.append(
            Candle(
                symbol=base.symbol,
                source=base.source,
                source_ts=end,
                ingest_ts=ingest_ts,
                timeframe=target,
                open_time=start,
                open=group[0].open,
                high=max(c.high for c in group),
                low=min(c.low for c in group),
                close=group[-1].close,
                volume=sum((c.volume for c in group), start=group[0].volume * 0),
                turnover=_total([c.turnover for c in group]),
                confirmed=True,
            )
        )
    return out
