"""Where liquidations probably lie, estimated from open interest. An ESTIMATE, never a fact.

Nobody outside the exchange knows at what price and with what leverage others entered. This is
what can be calculated:

* open interest that rose in an hour means new positions, entered near the price of that hour,
  as many long as short;
* with leverage L a long is liquidated about 1/L below its entry and a short 1/L above it;
* a level that the price has touched is gone, and when open interest falls, all levels shrink
  with it;
* positions older than two weeks are left out: by then most of them were replaced.

The leverages are an assumption, each for an equal part because nothing better is known. These
numbers are fixed here and are not a setting: a number that may be tuned can be made to fit.

Nothing is taken from the future. A value of open interest is used from two hours after its
stamp on, in a test as well as live, and an estimate depends only on the two weeks before it.
Without those two weeks it is unknown.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

from btcbot.contracts.common import Timeframe
from btcbot.core.time import floor
from btcbot.quant.series import FloatArray
from btcbot.storage.market_repo import MarketRepository

HOUR = timedelta(hours=1)
WINDOW = timedelta(days=14)
LAG = timedelta(hours=2)
LEVERAGE = np.array([5.0, 10.0, 25.0, 50.0])
MARGIN = 0.005  # what the exchange keeps back: the liquidation comes a little earlier
REACH = 10  # % from the price; what lies further away is left out
WIDTH = 0.005  # levels this close together (0.5%) are one cluster
MOST_MISSING = 0.02  # of the hours in the window
_W, _L = int(WINDOW / HOUR), int(LAG / HOUR)


@dataclass(frozen=True)
class Levels:
    """What is left at one moment. ``share``: % of all open positions on that side."""

    longs: FloatArray  # prices at which longs are liquidated, ascending
    long_share: FloatArray
    shorts: FloatArray
    short_share: FloatArray


@dataclass(frozen=True)
class Cluster:
    price: float
    share: float


def _sorted(p: FloatArray, w: FloatArray) -> tuple[FloatArray, FloatArray]:
    use = np.isfinite(p) & np.isfinite(w) & (w > 0)
    order = np.argsort(p[use], kind="stable")
    return p[use][order], w[use][order]


class Estimates:
    """One coin over a period. Hour ``k`` begins ``k`` hours after ``start``."""

    def __init__(
        self,
        start: datetime,
        interest: FloatArray,  # at the start of each hour; nan = not known
        high: FloatArray,  # of the candle of each hour
        low: FloatArray,
        price: FloatArray,  # its typical price
    ) -> None:
        self._start, self._oi = start, interest
        self._high, self._low = high, low
        n = len(interest)
        before = np.concatenate([[np.nan], interest[:-1]])
        with np.errstate(invalid="ignore", divide="ignore"):
            new = np.where(interest > before, interest - before, 0.0)
            left = np.minimum(1.0, interest / before)
        self._new = new / len(LEVERAGE)
        self._left = np.where(np.isfinite(left), left, 1.0)
        self._entry = np.concatenate([[np.nan], price[:-1]])  # of the hour that ends here
        self._bad = ~(np.isfinite(interest) & np.isfinite(low)) if n else np.zeros(0, bool)
        self._known: dict[int, Levels | None] = {}
        self.until: datetime | None = None  # a candle that is still open counts as at this moment

    def at(self, t: datetime) -> Levels | None:
        """As known at the last full hour until ``t``; None if too much is missing."""
        if self.until is not None and t > self.until:
            t = self.until
        k = int((floor(t, HOUR) - self._start) / HOUR)
        if k not in self._known:
            self._known[k] = self._levels(k)
        return self._known[k]

    def _levels(self, k: int) -> Levels | None:
        """Positions entered in the hours that ended at a .. b - 1, and the candles until k."""
        a, b = k - _L + 1 - _W, k - _L + 1
        if a < 1 or k > len(self._oi) or not np.isfinite(self._oi[b - 1]) or self._oi[b - 1] <= 0:
            return None
        if self._bad[a:b].mean() > MOST_MISSING or not np.isfinite(self._low[b:k]).all():
            return None
        left = self._left[a:b]
        later = np.concatenate([np.cumprod(left[::-1])[::-1][1:], [1.0]])
        size = self._new[a:b] * later / self._oi[b - 1] * 100
        lowest = np.fmin.accumulate(self._low[a:k][::-1])[::-1][: b - a, None]
        highest = np.fmax.accumulate(self._high[a:k][::-1])[::-1][: b - a, None]
        entry = self._entry[a:b, None]
        long, short = entry * (1 - 1 / LEVERAGE + MARGIN), entry * (1 + 1 / LEVERAGE - MARGIN)
        w = np.broadcast_to(size[:, None], long.shape)
        return Levels(
            *_sorted(long.ravel(), np.where(lowest > long, w, 0.0).ravel()),
            *_sorted(short.ravel(), np.where(highest < short, w, 0.0).ravel()),
        )

    # ---------------------------------------------------------------- answers
    def above(self, t: datetime, close: float, pct: float) -> float | None:
        """Shorts that would be liquidated if the price rose ``pct`` %, in % of all shorts."""
        x = self.at(t)
        if x is None:
            return None
        a, b = np.searchsorted(x.shorts, [close, close * (1 + pct / 100)], side="right")
        return float(x.short_share[a:b].sum())

    def below(self, t: datetime, close: float, pct: float) -> float | None:
        """Longs that would be liquidated if the price fell ``pct`` %, in % of all longs."""
        x = self.at(t)
        if x is None:
            return None
        a, b = np.searchsorted(x.longs, [close * (1 - pct / 100), close], side="left")
        return float(x.long_share[a:b].sum())

    def clusters(self, t: datetime, close: float, up: bool, most: int = 1) -> list[Cluster]:
        """The largest within ``REACH`` % on one side of ``close``, largest first."""
        x = self.at(t)
        if x is None:
            return []
        p, w = (x.shorts, x.short_share) if up else (x.longs, x.long_share)
        inside = (p > close) if up else (p < close)
        inside &= abs(p / close - 1) <= REACH / 100
        p, w = p[inside], w[inside]
        if not len(p):
            return []
        box = np.floor(np.log(p) / WIDTH).astype(np.int64)
        box -= box.min()
        size, value = np.bincount(box, w), np.bincount(box, w * p)
        found = [Cluster(float(value[i] / size[i]), float(size[i])) for i in np.nonzero(size)[0]]
        found.sort(key=lambda c: (-round(c.share, 9), abs(c.price - close)))
        return found[:most]

    def swept(self, t: datetime) -> tuple[float, float] | None:
        """(longs, shorts) in % that the candle of the hour from ``t`` on ran through."""
        x, k = self.at(t), int((t - self._start) / HOUR)
        if x is None or k >= len(self._low) or not np.isfinite(self._low[k]):
            return None
        return (
            float(x.long_share[x.longs >= self._low[k]].sum()),
            float(x.short_share[x.shorts <= self._high[k]].sum()),
        )


def load(m: MarketRepository, symbol: str, start: datetime, end: datetime) -> Estimates:
    """Everything from ``start`` on that was known at ``end``. The first estimate is there about
    two weeks later than ``start``."""
    first, last = floor(start, HOUR), floor(end, HOUR)
    n = max(0, int((last - first) / HOUR))
    interest, high, low, price = (np.full(n, np.nan) for _ in range(4))
    for t, x in m.open_interest(symbol, "1h", first, last).items():
        k, rest = divmod(t - first, HOUR)
        if not rest:
            interest[k] = x
    for t, (_, h, lo, c, _) in m.prices(symbol, Timeframe.H1, first, last).items():
        k = (t - first) // HOUR
        high[k], low[k], price[k] = float(h), float(lo), (float(h) + float(lo) + float(c)) / 3
    return Estimates(first, interest, high, low, price)
