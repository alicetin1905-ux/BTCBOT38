"""Cross-market metrics: correlation, beta, relative strength, relative
volume and volatility, and the synthetic ETH/BTC cross.

All on synchronised bars (:mod:`btcbot.btc_influence.sync`). Undefined
values are ``None``, never guessed. Correlation describes association,
not causation.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

from btcbot.btc_influence.sync import Synced, common_close, synced
from btcbot.quant.indicators import ema
from btcbot.quant.series import Bars, FloatArray


def pearson(x: FloatArray, y: FloatArray) -> float | None:
    """Pearson correlation; None for fewer than 2 points or zero variance."""
    if len(x) != len(y):
        raise ValueError("length mismatch")
    if len(x) < 2:
        return None
    dx, dy = x - x.mean(), y - y.mean()
    sxx, syy = float(dx @ dx), float(dy @ dy)
    if sxx <= 0.0 or syy <= 0.0:
        return None
    r = float(dx @ dy) / math.sqrt(sxx * syy)
    return max(-1.0, min(1.0, r))


def beta(alt: FloatArray, btc: FloatArray) -> float | None:
    """cov(alt, btc) / var(btc); None without variance in BTC."""
    if len(alt) != len(btc):
        raise ValueError("length mismatch")
    if len(alt) < 2:
        return None
    db = btc - btc.mean()
    var = float(db @ db)
    if var <= 0.0:
        return None
    return float((alt - alt.mean()) @ db) / var


@dataclass(frozen=True, slots=True)
class Correlation:
    rho: float | None  # None if the sample is too small or a series is flat
    beta: float | None
    samples: int
    required: int

    @property
    def sufficient(self) -> bool:
        return self.samples >= self.required


def correlation(sync: Synced, min_samples: int) -> Correlation:
    if sync.samples < min_samples:
        return Correlation(None, None, sync.samples, min_samples)
    return Correlation(
        pearson(sync.ret_a, sync.ret_b), beta(sync.ret_a, sync.ret_b), sync.samples, min_samples
    )


def _end_open(a: Bars, t: datetime) -> datetime | None:
    k = a.closed_by(t)
    return a.open_time[k - 1] if k else None


def relative_strength(alt: Bars, btc: Bars, t: datetime, n: int) -> float | None:
    """Alt return minus BTC return over the same n bars ending at the last
    bar closed by ``t``. Both series need both end points."""
    end = _end_open(alt, t)
    if end is None:
        return None
    start = end - n * alt.timeframe.duration
    e, s = common_close(alt, btc, end), common_close(alt, btc, start)
    if e is None or s is None:
        return None
    return (e[0] / s[0] - 1.0) - (e[1] / s[1] - 1.0)


def ratio(alt_value: float | None, btc_value: float | None) -> float | None:
    """alt / btc for positive, finite inputs (relative volume, relative volatility)."""
    if alt_value is None or btc_value is None:
        return None
    if not (math.isfinite(alt_value) and math.isfinite(btc_value)) or btc_value <= 0:
        return None
    return alt_value / btc_value


@dataclass(frozen=True, slots=True)
class CrossTrend:
    """Synthetic cross (e.g. ETHUSDT / BTCUSDT): change over n bars and EMA trend."""

    change: float | None
    trend: int | None  # +1 fast EMA above slow, -1 below, 0 equal, None undefined
    samples: int


def cross_trend(a: Bars, b: Bars, t: datetime, n: int, fast: int, slow: int) -> CrossTrend:
    end = _end_open(a, t)
    change = None
    if end is not None:
        e = common_close(a, b, end)
        s = common_close(a, b, end - n * a.timeframe.duration)
        if e is not None and s is not None:
            change = (e[0] / e[1]) / (s[0] / s[1]) - 1.0
    window = (slow * 3) * a.timeframe.duration
    sync = synced(a, b, t, window)
    run = _contiguous_tail(sync.open_time, a.timeframe.duration)
    trend = None
    if run >= slow:
        r = sync.close_a[-run:] / sync.close_b[-run:]
        f, s_ = ema(r, fast)[-1], ema(r, slow)[-1]
        if np.isfinite(f) and np.isfinite(s_):
            trend = 1 if f > s_ else -1 if f < s_ else 0
    return CrossTrend(change, trend, run)


def _contiguous_tail(times: tuple[datetime, ...], step: timedelta) -> int:
    """Length of the final run of consecutive bars."""
    if not times:
        return 0
    k = 1
    while k < len(times) and times[-k] - times[-k - 1] == step:
        k += 1
    return k
