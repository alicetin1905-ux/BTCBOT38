"""The score of ATLAS, the dashboard of the owner: -100 to +100 (RESEARCH_LOG.md, round 6).

Rebuilt from its original code (repository ATLAS, index.html, commit 081d6d5) for closed candles.
Every rule and number here is a choice of that page, also where another definition is more usual.
Left out, because the bot has no history of them: funding, open interest, accounts, order book and
last trades in the flow group, and the vote of the 1D chart.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from btcbot.quant.indicators import atr, bollinger, ema, macd, rsi, true_range
from btcbot.quant.series import FloatArray
from btcbot.strategies.chandelier import chandelier, zlsma

#: Closed candles the page works with: it loads 500, the last of which is still forming.
LOADED = 499
MIN_CANDLES = 219
MIN_VOTE_CANDLES = 209
SHARES = {"trend": 0.35, "momentum": 0.25, "structure": 0.20, "flow": 0.20}
MAX_TRIM = 0.35


@dataclass(frozen=True, slots=True, eq=False)
class Candles:
    """Closed candles of one chart without gaps, the oldest first."""

    high: FloatArray
    low: FloatArray
    close: FloatArray
    volume: FloatArray

    def __len__(self) -> int:
        return len(self.close)

    def last(self, n: int) -> Candles:
        return Candles(self.high[-n:], self.low[-n:], self.close[-n:], self.volume[-n:])


@dataclass(frozen=True, slots=True)
class Score:
    total: int
    groups: dict[str, float]  # -1 to +1
    trim: float  # 1 = the other charts do not disagree
    atr: float
    #: The Chandelier line: positive below the price (LONG), negative above it (SHORT).
    line: float


def _clamp(x: float) -> float:
    return max(-1.0, min(1.0, x)) if math.isfinite(x) else 0.0


def _up(condition: bool | np.bool_) -> float:
    return 1.0 if condition else -1.0


def _wilder(x: FloatArray, n: int) -> FloatArray:
    """Smoothed as the ATR; the mean of the first ``n`` values starts it."""
    out = np.full(len(x), np.nan)
    first = int(np.flatnonzero(np.isfinite(x))[0]) + n - 1
    value = float(np.mean(x[first - n + 1 : first + 1]))
    out[first] = value
    for i in range(first + 1, len(x)):
        value = (value * (n - 1) + float(x[i])) / n
        out[i] = value
    return out


def _supertrend(c: Candles, n: int, factor: float) -> float:
    """The side of the last candle. The page compares a close with the line of the same candle."""
    width, middle = factor * atr(c.high, c.low, c.close, n), (c.high + c.low) / 2
    side, above, below = 1.0, math.inf, -math.inf
    for i in range(n - 1, len(c)):
        up, down = float(middle[i] + width[i]), float(middle[i] - width[i])
        before = float(c.close[i - 1])
        above = up if up < above or before > above else above
        below = down if down > below or before < below else below
        side = 1.0 if c.close[i] > above else -1.0 if c.close[i] < below else side
    return side


def _direction(c: Candles, n: int = 14) -> float:
    """ADX with the side of DI: nothing below 20, full from 40."""
    up, down = np.diff(c.high, prepend=c.high[0]), -np.diff(c.low, prepend=c.low[0])
    spread = _wilder(true_range(c.high, c.low, c.close), n)
    plus = _wilder(np.where((up > down) & (up > 0), up, 0.0), n)
    minus = _wilder(np.where((down > up) & (down > 0), down, 0.0), n)
    both = plus + minus
    with np.errstate(divide="ignore", invalid="ignore"):
        dx = np.where(both > 0, 100 * np.abs(plus - minus) / both, 0.0)
    dx[np.isnan(spread)] = np.nan
    strength = float(_wilder(dx, n)[-1])
    return 0.0 if strength < 20 else _up(plus[-1] > minus[-1]) * min(1.0, (strength - 20) / 20)


def _middle(c: Candles, n: int, end: int) -> float:
    return float(c.high[end - n : end].max() + c.low[end - n : end].min()) / 2


def _cloud(c: Candles) -> float:
    """Above or below the cloud of Ichimoku 9/26/52, drawn 26 candles ahead."""
    end = len(c) - 26
    a = (_middle(c, 9, end) + _middle(c, 26, end)) / 2
    b, close = _middle(c, 52, end), float(c.close[-1])
    return 1.0 if close > max(a, b) else -1.0 if close < min(a, b) else 0.0


def _stochastic_rsi(r: FloatArray) -> float:
    recent = sliding_window_view(np.nan_to_num(r[-18:], nan=0.0), 14)
    low, high, now = recent.min(axis=1), recent.max(axis=1), recent[:, -1]
    with np.errstate(divide="ignore", invalid="ignore"):
        raw = np.where(high > low, 100 * (now - low) / (high - low), 50.0)
    k = sliding_window_view(raw, 3).mean(axis=1)
    fast = float(k[-1])
    gap = _clamp((fast - float(k.mean())) / 15)
    return 0.0 if (fast >= 80 and gap > 0) or (fast <= 20 and gap < 0) else gap


def _swings(c: Candles) -> float:
    """Higher highs with higher lows, or the reverse, over the last two swings of each."""

    def last_two(x: FloatArray) -> list[float]:
        w = sliding_window_view(x, 5)
        top = (w[:, 2:3] > w[:, [0, 1, 3, 4]]).all(axis=1)
        return [float(v) for v in w[top, 2][-2:]]

    highs, lows = last_two(c.high), last_two(-c.low)
    if len(highs) < 2 or len(lows) < 2:
        return 0.0
    higher_high, higher_low = highs[1] > highs[0], lows[1] < lows[0]
    return 1.0 if higher_high and higher_low else 0.0 if higher_high or higher_low else -1.0


def vote(c: Candles) -> int | None:
    """What another chart says, -4 to +4. None with too few candles: it does not count."""
    c = c.last(LOADED)
    if len(c) < MIN_VOTE_CANDLES:
        return None
    slow = float(ema(c.close, 200)[-1])
    return int(
        _up(c.close[-1] > slow)
        + _up(ema(c.close, 50)[-1] > slow)
        + _up(chandelier(c.high, c.low, c.close, 4, 2)[-1] > 0)
        + _up(rsi(c.close, 14)[-1] > 50)
    )


def score(
    c: Candles, today: int, day_before: tuple[float, float, float], votes: Sequence[int | None]
) -> Score | None:
    """``today``: how many of the last candles belong to the UTC day of the last one.
    ``day_before``: high, low and close of the last complete UTC day.
    ``votes``: of the other charts. None with too few candles."""
    c = c.last(LOADED)
    if len(c) < MIN_CANDLES:
        return None
    high, low, close, volume = c.high, c.low, c.close, c.volume
    price, spread = float(close[-1]), float(atr(high, low, close, 14)[-1])
    typical = (high + low + close) / 3

    def in_atr(distance: float, full: float) -> float:
        return _clamp(distance / (full * spread)) if spread else 0.0

    # Trend
    fast, middle, slow = (float(ema(close, n)[-1]) for n in (20, 50, 200))
    line = float(chandelier(high, low, close, 4, 2)[-1])
    average = zlsma(close, 32)
    side = _up(price > average[-1])
    trend = [
        (1.0 if fast > middle > slow else -1.0 if fast < middle < slow else 0.0, 8),
        (in_atr(price - slow, 3), 6),
        (_supertrend(c, 10, 3), 7),
        (_up(line > 0), 7),
        (side if side == _up(average[-1] > average[-4]) else 0.0, 5),
        (_direction(c), 5),
        (_cloud(c), 5),
    ]
    # Momentum
    r = rsi(close, 14)
    histogram = macd(close, 5, 35, 5)[2]
    recent = histogram[-50:]
    usual = float(np.abs(recent[np.isfinite(recent)]).mean())
    mean = float(typical[-20:].mean())
    deviation = float(np.abs(typical[-20:] - mean).mean())
    top, bottom = float(high[-14:].max()), float(low[-14:].min())
    momentum = [
        (_clamp((float(r[-1]) - 50) / 20), 6),
        (_clamp(float(histogram[-1]) / (2 * usual)) if usual else 0.0, 7),
        (_stochastic_rsi(r), 4),
        (_clamp((float(typical[-1]) - mean) / (0.015 * deviation) / 200) if deviation else 0.0, 3),
        (_clamp((50 - 100 * (top - price) / (top - bottom)) / 30) if top > bottom else 0.0, 3),
        (in_atr(price - float(close[-11]), 3), 3),
    ]
    # Structure
    band = float(bollinger(close, 20, 2)[4][-1])
    v_today = float(volume[-today:].sum())
    value = float((typical[-today:] * volume[-today:]).sum()) / v_today if v_today else price
    structure = [
        (_clamp((band - 0.5) / 0.5), 3),
        (_swings(c), 6),
        (in_atr(price - value, 2), 4),
        (in_atr(price - sum(day_before) / 3, 2), 3),
    ]
    # Flow
    traded = float(volume[-10:].sum())
    signed = float((np.sign(np.diff(close[-11:])) * volume[-10:]).sum())
    moved, money = np.diff(typical[-15:]), (typical * volume)[-14:]
    into, out_of = float(money[moved > 0].sum()), float(money[moved < 0].sum())
    flow = [
        (_clamp(signed / traded) if traded else 0.0, 4),
        (_clamp((50 - 100 / (1 + into / out_of)) / 25) if out_of else 1.0, 3),
    ]
    groups = {
        name: sum(v * w for v, w in parts) / sum(w for _, w in parts)
        for name, parts in zip(SHARES, (trend, momentum, structure, flow), strict=True)
    }
    raw = sum(SHARES[k] * v for k, v in groups.items())
    # The other charts can only take away, when together they point the other way.
    said = [v / 4 for v in votes if v is not None]
    lean = sum(said) / len(said) if said else 0.0
    trim = 1 - MAX_TRIM * max(0.0, -lean * float(np.sign(raw)))
    return Score(math.floor(raw * trim * 100 + 0.5), groups, trim, spread, line)
