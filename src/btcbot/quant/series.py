"""Bar series built from confirmed candles, split into gap-free segments.

Gap policy (DECISION_LOG D-031): a missing candle breaks the series. Every
indicator and structure is computed per contiguous segment, so warm-up
restarts after a gap and no value ever spans missing data (fail-closed).
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

import numpy as np
import numpy.typing as npt

from btcbot.contracts import Candle
from btcbot.contracts.common import Timeframe

FloatArray = npt.NDArray[np.float64]


class SeriesError(ValueError):
    """Candles that cannot form one analysable series."""


@dataclass(frozen=True, slots=True)
class Segment:
    start: int  # inclusive index into the Bars arrays
    stop: int  # exclusive

    def __len__(self) -> int:
        return self.stop - self.start


@dataclass(frozen=True, slots=True, eq=False)
class Bars:
    """Column view of confirmed candles for one symbol and timeframe.

    Floats feed the indicators; the Decimal columns keep exact prices for
    structure levels, which become contract prices.
    """

    symbol: str
    timeframe: Timeframe
    open_time: tuple[datetime, ...]
    open: FloatArray
    high: FloatArray
    low: FloatArray
    close: FloatArray
    volume: FloatArray
    turnover: FloatArray
    open_d: tuple[Decimal, ...]
    high_d: tuple[Decimal, ...]
    low_d: tuple[Decimal, ...]
    close_d: tuple[Decimal, ...]
    segments: tuple[Segment, ...]

    def __len__(self) -> int:
        return len(self.open_time)

    def close_time(self, i: int) -> datetime:
        """When bar ``i`` closed: the moment its values became known."""
        return self.open_time[i] + self.timeframe.duration

    def segment_of(self, i: int) -> Segment:
        for seg in self.segments:
            if seg.start <= i < seg.stop:
                return seg
        raise IndexError(i)

    def closed_by(self, t: datetime) -> int:
        """Number of bars whose close is at or before ``t``."""
        return bisect_right(self.open_time, t - self.timeframe.duration)

    def find(self, open_time: datetime) -> int | None:
        """Index of the bar opening at ``open_time``, if present."""
        k = bisect_left(self.open_time, open_time)
        return k if k < len(self) and self.open_time[k] == open_time else None

    def upto(self, t: datetime) -> Bars:
        """The bars closed by ``t``: what an observer had at ``t``."""
        return self.head(self.closed_by(t))

    def head(self, k: int) -> Bars:
        """The first ``k`` bars, as an observer at ``close_time(k - 1)`` saw them."""
        src = self
        if not 0 <= k <= len(src):
            raise SeriesError(f"head({k}) out of range for {len(src)} bars")
        segs = tuple(Segment(s.start, min(s.stop, k)) for s in src.segments if s.start < k)
        return Bars(
            symbol=src.symbol,
            timeframe=src.timeframe,
            open_time=src.open_time[:k],
            open=src.open[:k].copy(),
            high=src.high[:k].copy(),
            low=src.low[:k].copy(),
            close=src.close[:k].copy(),
            volume=src.volume[:k].copy(),
            turnover=src.turnover[:k].copy(),
            open_d=src.open_d[:k],
            high_d=src.high_d[:k],
            low_d=src.low_d[:k],
            close_d=src.close_d[:k],
            segments=segs,
        )

    @staticmethod
    def from_candles(candles: Sequence[Candle]) -> Bars:
        """Validate and convert. Rejects mixed series, unconfirmed bars,
        duplicates and unsorted input rather than guessing."""
        if not candles:
            raise SeriesError("no candles")
        symbol, tf = candles[0].symbol, candles[0].timeframe
        step = tf.duration
        segments: list[Segment] = []
        start = 0
        for i, c in enumerate(candles):
            if c.symbol != symbol or c.timeframe is not tf:
                raise SeriesError("candles must share one symbol and timeframe")
            if not c.confirmed:
                raise SeriesError(f"unconfirmed candle at {c.open_time}: closed bars only")
            if i:
                delta = c.open_time - candles[i - 1].open_time
                if delta <= timedelta(0):
                    raise SeriesError(f"candles not strictly increasing at {c.open_time}")
                if delta != step:
                    segments.append(Segment(start, i))
                    start = i
        segments.append(Segment(start, len(candles)))

        def col(name: str) -> FloatArray:
            values = [getattr(c, name) for c in candles]
            return np.array([np.nan if v is None else float(v) for v in values], dtype=np.float64)

        return Bars(
            symbol=symbol,
            timeframe=tf,
            open_time=tuple(c.open_time for c in candles),
            open=col("open"),
            high=col("high"),
            low=col("low"),
            close=col("close"),
            volume=col("volume"),
            turnover=col("turnover"),
            open_d=tuple(c.open for c in candles),
            high_d=tuple(c.high for c in candles),
            low_d=tuple(c.low for c in candles),
            close_d=tuple(c.close for c in candles),
            segments=tuple(segments),
        )
