"""Technical indicators on one contiguous segment (spec §6).

Conventions (IMPLEMENTATION_PLAN Phase 3 rules table, DECISION_LOG D-032):

* Output arrays have the input length. Values that are not yet defined
  (warm-up) or undefined (division by zero) are NaN: "no signal".
* Value ``i`` uses inputs ``<= i`` only.
* Input arrays must be finite: one gap-free segment of real bars. Use
  :func:`compute` for a whole :class:`Bars` series.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import UTC, datetime

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from btcbot.config.models import QuantConfig
from btcbot.quant.series import Bars, FloatArray


class IndicatorError(ValueError):
    pass


def _check(x: FloatArray, n: int, *, min_n: int = 1) -> None:
    if n < min_n:
        raise IndicatorError(f"period must be >= {min_n}, got {n}")
    if x.ndim != 1:
        raise IndicatorError("1-D input required")
    if not np.all(np.isfinite(x)):
        raise IndicatorError("input contains NaN/inf: pass one gap-free segment")


def _nan(length: int) -> FloatArray:
    return np.full(length, np.nan, dtype=np.float64)


def sma(x: FloatArray, n: int) -> FloatArray:
    """Simple moving average; first valid index n-1."""
    _check(x, n)
    out = _nan(len(x))
    if len(x) >= n:
        out[n - 1 :] = sliding_window_view(x, n).mean(axis=1)
    return out


def ema(x: FloatArray, n: int) -> FloatArray:
    """EMA with alpha 2/(n+1), seeded by the SMA of the first n values.

    Leading NaNs (another indicator's warm-up) are skipped: the seed is the
    mean of the first n finite values. NaN after the first finite value is
    rejected.
    """
    if n < 1:
        raise IndicatorError(f"period must be >= 1, got {n}")
    out = _nan(len(x))
    finite = np.flatnonzero(np.isfinite(x))
    if finite.size == 0:
        return out
    f = int(finite[0])
    if not np.all(np.isfinite(x[f:])):
        raise IndicatorError("NaN after the first finite value")
    if len(x) - f < n:
        return out
    alpha = 2.0 / (n + 1)
    value = float(np.mean(x[f : f + n]))
    out[f + n - 1] = value
    for i in range(f + n, len(x)):
        value = alpha * float(x[i]) + (1.0 - alpha) * value
        out[i] = value
    return out


def rsi(close: FloatArray, n: int) -> FloatArray:
    """Wilder RSI; first valid index n. Flat prices give 50, no losses 100."""
    _check(close, n)
    out = _nan(len(close))
    if len(close) <= n:
        return out
    delta = np.diff(close)
    gain = np.where(delta > 0, delta, 0.0)
    loss = np.where(delta < 0, -delta, 0.0)
    avg_gain = float(np.mean(gain[:n]))
    avg_loss = float(np.mean(loss[:n]))
    out[n] = _rsi_value(avg_gain, avg_loss)
    for i in range(n + 1, len(close)):
        avg_gain = (avg_gain * (n - 1) + float(gain[i - 1])) / n
        avg_loss = (avg_loss * (n - 1) + float(loss[i - 1])) / n
        out[i] = _rsi_value(avg_gain, avg_loss)
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0.0:
        return 50.0 if avg_gain == 0.0 else 100.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def macd(
    close: FloatArray, fast: int, slow: int, signal: int
) -> tuple[FloatArray, FloatArray, FloatArray]:
    """MACD line, signal line, histogram."""
    _check(close, fast)
    if fast >= slow:
        raise IndicatorError("fast period must be shorter than slow")
    line = ema(close, fast) - ema(close, slow)
    sig = ema(line, signal)
    return line, sig, line - sig


def true_range(high: FloatArray, low: FloatArray, close: FloatArray) -> FloatArray:
    """First bar: high - low (no previous close in the segment)."""
    for a in (high, low, close):
        _check(a, 1)
    tr = high - low
    if len(close) > 1:
        prev = close[:-1]
        tr[1:] = np.maximum.reduce(
            [high[1:] - low[1:], np.abs(high[1:] - prev), np.abs(low[1:] - prev)]
        )
    return tr


def atr(high: FloatArray, low: FloatArray, close: FloatArray, n: int) -> FloatArray:
    """Wilder ATR; first valid index n-1 (mean of the first n true ranges)."""
    tr = true_range(high, low, close)
    _check(tr, n)
    out = _nan(len(tr))
    if len(tr) < n:
        return out
    value = float(np.mean(tr[:n]))
    out[n - 1] = value
    for i in range(n, len(tr)):
        value = (value * (n - 1) + float(tr[i])) / n
        out[i] = value
    return out


def bollinger(
    close: FloatArray, n: int, k: float
) -> tuple[FloatArray, FloatArray, FloatArray, FloatArray, FloatArray]:
    """Middle, upper, lower, bandwidth ((u-l)/m), %b ((c-l)/(u-l)).

    Population standard deviation over the window. %b is NaN when the band
    has zero width (flat prices).
    """
    _check(close, n, min_n=2)
    mid = sma(close, n)
    std = _nan(len(close))
    if len(close) >= n:
        std[n - 1 :] = sliding_window_view(close, n).std(axis=1, ddof=0)
    upper = mid + k * std
    lower = mid - k * std
    width = upper - lower
    with np.errstate(divide="ignore", invalid="ignore"):
        bandwidth = np.where(mid > 0, width / mid, np.nan)
        pct_b = np.where(width > 0, (close - lower) / width, np.nan)
    return mid, upper, lower, bandwidth, pct_b


def vwap(open_time: tuple[datetime, ...], turnover: FloatArray, volume: FloatArray) -> FloatArray:
    """Session VWAP anchored at 00:00 UTC: cumulative turnover / volume.

    Fail-closed: a day whose 00:00 bar is not in the segment (the segment
    starts mid-day) gets NaN for that day. NaN until volume > 0, and from the first bar
    of a day whose turnover the source does not give.
    """
    _check(np.nan_to_num(turnover, nan=0.0, posinf=np.inf, neginf=-np.inf), 1)
    _check(volume, 1)
    if len(open_time) != len(volume):
        raise IndicatorError("length mismatch")
    out = _nan(len(volume))
    cum_t = cum_v = 0.0
    day = None
    anchored = False
    for i, t in enumerate(open_time):
        d = t.astimezone(UTC).date()
        if d != day:
            day = d
            cum_t = cum_v = 0.0
            anchored = t.astimezone(UTC).time() == datetime.min.time()
        cum_t += float(turnover[i])
        cum_v += float(volume[i])
        if anchored and cum_v > 0.0:
            out[i] = cum_t / cum_v
    return out


def relative_volume(volume: FloatArray, n: int) -> FloatArray:
    """volume / mean of the previous n bars (current bar excluded); first valid index n."""
    _check(volume, n)
    out = _nan(len(volume))
    if len(volume) > n:
        base = sliding_window_view(volume[:-1], n).mean(axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            out[n:] = np.where(base > 0, volume[n:] / base, np.nan)
    return out


def momentum(close: FloatArray, n: int) -> FloatArray:
    """close / close[n bars ago] - 1; first valid index n."""
    _check(close, n)
    out = _nan(len(close))
    if len(close) > n:
        out[n:] = close[n:] / close[:-n] - 1.0
    return out


def volatility(close: FloatArray, n: int) -> FloatArray:
    """Sample std (ddof=1) of the last n log returns; first valid index n."""
    _check(close, n, min_n=2)
    out = _nan(len(close))
    if len(close) > n:
        r = np.diff(np.log(close))
        out[n:] = sliding_window_view(r, n).std(axis=1, ddof=1)
    return out


def body_ratio(
    open_: FloatArray, high: FloatArray, low: FloatArray, close: FloatArray
) -> FloatArray:
    """|close - open| / (high - low); NaN for a zero-range bar."""
    for a in (open_, high, low, close):
        _check(a, 1)
    rng = high - low
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(rng > 0, np.abs(close - open_) / rng, np.nan)


def volume_acceleration(volume: FloatArray, n: int) -> FloatArray:
    """mean(last n volumes) / mean(previous n) - 1; first valid index 2n-1."""
    _check(volume, n)
    out = _nan(len(volume))
    if len(volume) >= 2 * n:
        means = sliding_window_view(volume, n).mean(axis=1)  # means[j] covers j..j+n-1
        recent = means[n:]
        prior = means[:-n]
        with np.errstate(divide="ignore", invalid="ignore"):
            out[2 * n - 1 :] = np.where(prior > 0, recent / prior - 1.0, np.nan)
    return out


@dataclass(frozen=True, slots=True, eq=False)
class Indicators:
    """All §6 indicators for a :class:`Bars` series, aligned to its bars."""

    sma: FloatArray
    ema_fast: FloatArray
    ema_slow: FloatArray
    ema_trend: FloatArray
    rsi: FloatArray
    macd: FloatArray
    macd_signal: FloatArray
    macd_hist: FloatArray
    atr: FloatArray
    atr_pct: FloatArray  # atr / close
    bb_mid: FloatArray
    bb_upper: FloatArray
    bb_lower: FloatArray
    bb_bandwidth: FloatArray
    bb_pct_b: FloatArray
    vwap: FloatArray
    relative_volume: FloatArray
    momentum: FloatArray
    volatility: FloatArray
    body_ratio: FloatArray
    volume_acceleration: FloatArray

    @staticmethod
    def names() -> tuple[str, ...]:
        return tuple(f.name for f in fields(Indicators))

    def get(self, name: str) -> FloatArray:
        value: FloatArray = getattr(self, name)
        return value

    def at(self, i: int) -> dict[str, float]:
        """Values at bar ``i``; NaN entries (undefined) are omitted."""
        out: dict[str, float] = {}
        for name in self.names():
            v = float(self.get(name)[i])
            if np.isfinite(v):
                out[name] = v
        return out


def _segment(bars: Bars, a: int, b: int, cfg: QuantConfig) -> dict[str, FloatArray]:
    o, h, lo, c = bars.open[a:b], bars.high[a:b], bars.low[a:b], bars.close[a:b]
    v, t = bars.volume[a:b], bars.turnover[a:b]
    line, sig, hist = macd(c, cfg.macd_fast, cfg.macd_slow, cfg.macd_signal)
    a_tr = atr(h, lo, c, cfg.atr_period)
    mid, up, low_b, bw, pb = bollinger(c, cfg.bb_period, float(cfg.bb_std))
    return {
        "sma": sma(c, cfg.sma_period),
        "ema_fast": ema(c, cfg.ema_fast),
        "ema_slow": ema(c, cfg.ema_slow),
        "ema_trend": ema(c, cfg.ema_trend),
        "rsi": rsi(c, cfg.rsi_period),
        "macd": line,
        "macd_signal": sig,
        "macd_hist": hist,
        "atr": a_tr,
        "atr_pct": a_tr / c,
        "bb_mid": mid,
        "bb_upper": up,
        "bb_lower": low_b,
        "bb_bandwidth": bw,
        "bb_pct_b": pb,
        "vwap": vwap(bars.open_time[a:b], t, v),
        "relative_volume": relative_volume(v, cfg.relative_volume_period),
        "momentum": momentum(c, cfg.momentum_period),
        "volatility": volatility(c, cfg.volatility_period),
        "body_ratio": body_ratio(o, h, lo, c),
        "volume_acceleration": volume_acceleration(v, cfg.volume_acceleration_period),
    }


def compute(bars: Bars, cfg: QuantConfig) -> Indicators:
    """Indicators for every segment; warm-up restarts after each gap."""
    cols = {name: _nan(len(bars)) for name in Indicators.names()}
    for seg in bars.segments:
        for name, values in _segment(bars, seg.start, seg.stop, cfg).items():
            cols[name][seg.start : seg.stop] = values
    return Indicators(**cols)
