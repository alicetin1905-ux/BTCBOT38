"""Phase 3 indicators: warm-up, edge cases, independent references, gaps, lookahead."""

from __future__ import annotations

import math
import statistics
from datetime import timedelta

import numpy as np
import pytest

from btcbot.quant import indicators as ind
from btcbot.quant.series import Bars, SeriesError
from tests.quant_helpers import candle, from_closes, quant_cfg, random_walk, shift

NAN = float("nan")


def arr(xs: list[float]) -> np.ndarray:
    return np.array(xs, dtype=np.float64)


def same(a: np.ndarray, b: list[float], tol: float = 1e-9) -> bool:
    if len(a) != len(b):
        return False
    for x, y in zip(a.tolist(), b, strict=True):
        if math.isnan(x) or math.isnan(y):
            if not (math.isnan(x) and math.isnan(y)):
                return False
        elif abs(x - y) > tol * max(1.0, abs(y)):
            return False
    return True


# ------------------------------------------------ independent plain-Python references


def ref_sma(x: list[float], n: int) -> list[float]:
    return [NAN if i < n - 1 else sum(x[i - n + 1 : i + 1]) / n for i in range(len(x))]


def ref_ema(x: list[float], n: int) -> list[float]:
    out = [NAN] * len(x)
    if len(x) < n:
        return out
    a = 2 / (n + 1)
    out[n - 1] = sum(x[:n]) / n
    for i in range(n, len(x)):
        out[i] = a * x[i] + (1 - a) * out[i - 1]
    return out


def ref_rsi(c: list[float], n: int) -> list[float]:
    out = [NAN] * len(c)
    if len(c) <= n:
        return out
    ch = [c[i] - c[i - 1] for i in range(1, len(c))]
    g = sum(max(d, 0) for d in ch[:n]) / n
    lo = sum(max(-d, 0) for d in ch[:n]) / n

    def val(g: float, lo: float) -> float:
        if lo == 0:
            return 50.0 if g == 0 else 100.0
        return 100 - 100 / (1 + g / lo)

    out[n] = val(g, lo)
    for i in range(n + 1, len(c)):
        d = ch[i - 1]
        g = (g * (n - 1) + max(d, 0)) / n
        lo = (lo * (n - 1) + max(-d, 0)) / n
        out[i] = val(g, lo)
    return out


def ref_atr(h: list[float], lo: list[float], c: list[float], n: int) -> list[float]:
    tr = [h[0] - lo[0]] + [
        max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])) for i in range(1, len(c))
    ]
    out = [NAN] * len(c)
    if len(c) < n:
        return out
    out[n - 1] = sum(tr[:n]) / n
    for i in range(n, len(c)):
        out[i] = (out[i - 1] * (n - 1) + tr[i]) / n
    return out


# ------------------------------------------------------------- reference agreement


@pytest.fixture(scope="module")
def walk() -> Bars:
    return Bars.from_candles(random_walk(600, seed=7))


def test_sma_ema_match_reference(walk: Bars) -> None:
    c = walk.close.tolist()
    for n in (1, 2, 5, 20, 200):
        assert same(ind.sma(walk.close, n), ref_sma(c, n))
        assert same(ind.ema(walk.close, n), ref_ema(c, n))


def test_rsi_matches_reference(walk: Bars) -> None:
    for n in (1, 2, 14):
        assert same(ind.rsi(walk.close, n), ref_rsi(walk.close.tolist(), n))


def test_atr_matches_reference(walk: Bars) -> None:
    h, lo, c = walk.high.tolist(), walk.low.tolist(), walk.close.tolist()
    for n in (1, 14):
        assert same(ind.atr(walk.high, walk.low, walk.close, n), ref_atr(h, lo, c, n))


def test_macd_matches_reference(walk: Bars) -> None:
    c = walk.close.tolist()
    line, sig, hist = ind.macd(walk.close, 12, 26, 9)
    ref_line = [a - b for a, b in zip(ref_ema(c, 12), ref_ema(c, 26), strict=True)]
    assert same(line, ref_line)
    first = 25
    ref_sig = [NAN] * first + ref_ema(ref_line[first:], 9)
    assert same(sig, ref_sig)
    assert same(hist, [a - b for a, b in zip(ref_line, ref_sig, strict=True)])
    assert int(np.isnan(sig).sum()) == 25 + 8


def test_bollinger_matches_reference(walk: Bars) -> None:
    c = walk.close.tolist()
    mid, up, lo, bw, pb = ind.bollinger(walk.close, 20, 2.0)
    for i in range(19, len(c)):
        w = c[i - 19 : i + 1]
        m, s = statistics.fmean(w), statistics.pstdev(w)
        assert math.isclose(mid[i], m, rel_tol=1e-12)
        assert math.isclose(up[i], m + 2 * s, rel_tol=1e-9)
        assert math.isclose(lo[i], m - 2 * s, rel_tol=1e-9)
        assert math.isclose(bw[i], 4 * s / m, rel_tol=1e-6, abs_tol=1e-12)
        if s > 0:
            assert math.isclose(pb[i], (c[i] - (m - 2 * s)) / (4 * s), rel_tol=1e-6)
    assert np.isnan(mid[:19]).all() and np.isnan(pb[:19]).all()


def test_simple_ratio_indicators_match_reference(walk: Bars) -> None:
    c, v = walk.close.tolist(), walk.volume.tolist()
    o, h, lo = walk.open.tolist(), walk.high.tolist(), walk.low.tolist()
    mom = ind.momentum(walk.close, 10)
    vol = ind.volatility(walk.close, 20)
    rv = ind.relative_volume(walk.volume, 20)
    acc = ind.volume_acceleration(walk.volume, 10)
    br = ind.body_ratio(walk.open, walk.high, walk.low, walk.close)
    for i in range(len(c)):
        assert same(mom[i : i + 1], [c[i] / c[i - 10] - 1 if i >= 10 else NAN])
        rets = [math.log(c[j] / c[j - 1]) for j in range(i - 19, i + 1)] if i >= 20 else []
        assert same(vol[i : i + 1], [statistics.stdev(rets) if rets else NAN], tol=1e-7)
        base = statistics.fmean(v[i - 20 : i]) if i >= 20 else 0.0
        assert same(rv[i : i + 1], [v[i] / base if base > 0 else NAN])
        if i >= 19:
            prior = statistics.fmean(v[i - 19 : i - 9])
            exp = statistics.fmean(v[i - 9 : i + 1]) / prior - 1 if prior > 0 else NAN
        else:
            exp = NAN
        assert same(acc[i : i + 1], [exp])
        rng = h[i] - lo[i]
        assert same(br[i : i + 1], [abs(c[i] - o[i]) / rng if rng > 0 else NAN])


# ------------------------------------------------------------ warm-up and boundaries


def test_warm_up_nan_counts(walk: Bars) -> None:
    n = len(walk)
    expected = {
        "sma": 19,
        "ema_fast": 19,
        "ema_slow": 49,
        "ema_trend": 199,
        "rsi": 14,
        "macd": 25,
        "macd_signal": 33,
        "atr": 13,
        "bb_mid": 19,
        "relative_volume": 20,
        "momentum": 10,
        "volatility": 20,
        "volume_acceleration": 19,
    }
    got = ind.compute(walk, quant_cfg())
    for name, warm in expected.items():
        values = got.get(name)
        assert np.isnan(values[:warm]).all(), name
        assert not np.isnan(values[warm]), name
        assert len(values) == n


def test_short_and_empty_inputs_are_all_nan() -> None:
    empty = arr([])
    assert len(ind.sma(empty, 3)) == 0 and len(ind.ema(empty, 3)) == 0
    two = arr([1.0, 2.0])
    for out in (ind.sma(two, 3), ind.ema(two, 3), ind.rsi(two, 2), ind.momentum(two, 2)):
        assert np.isnan(out).all()
    assert np.isnan(ind.volume_acceleration(arr([1.0, 2.0, 3.0]), 2)).all()


def test_period_one() -> None:
    x = arr([3.0, 5.0, 4.0])
    assert same(ind.sma(x, 1), [3.0, 5.0, 4.0])
    assert same(ind.ema(x, 1), [3.0, 5.0, 4.0])
    assert same(ind.momentum(x, 1), [NAN, 5 / 3 - 1, 4 / 5 - 1])


@pytest.mark.parametrize("n", [0, -1])
def test_invalid_period_rejected(n: int) -> None:
    x = arr([1.0, 2.0, 3.0])
    for fn in (ind.sma, ind.ema, ind.rsi, ind.momentum, ind.relative_volume):
        with pytest.raises(ind.IndicatorError):
            fn(x, n)
    with pytest.raises(ind.IndicatorError):
        ind.volatility(x, 1)  # needs >= 2 returns
    with pytest.raises(ind.IndicatorError):
        ind.macd(x, 26, 12, 9)


def test_nan_input_rejected() -> None:
    with pytest.raises(ind.IndicatorError):
        ind.sma(arr([1.0, NAN, 3.0]), 2)
    with pytest.raises(ind.IndicatorError):
        ind.ema(arr([1.0, NAN, 3.0]), 2)


# ------------------------------------------------------------------- edge cases


def test_flat_prices() -> None:
    bars = Bars.from_candles(from_closes([100] * 60, spread="0"))
    got = ind.compute(bars, quant_cfg())
    assert set(got.rsi[14:].tolist()) == {50.0}
    assert set(got.atr[13:].tolist()) == {0.0}
    assert set(got.bb_bandwidth[19:].tolist()) == {0.0}
    assert np.isnan(got.bb_pct_b).all()  # zero-width band: undefined, not 0.5
    assert np.isnan(got.body_ratio).all()  # zero-range bars
    assert set(got.momentum[10:].tolist()) == {0.0}
    assert set(got.volatility[20:].tolist()) == {0.0}
    assert set(got.macd[25:].tolist()) == {0.0}


def test_rising_only_rsi_is_100() -> None:
    assert set(ind.rsi(arr([float(x) for x in range(1, 30)]), 14)[14:].tolist()) == {100.0}


def test_zero_volume() -> None:
    cs = [candle(i, 100, 101, 99, 100, v="0") for i in range(40)]
    bars = Bars.from_candles(cs)
    got = ind.compute(bars, quant_cfg())
    assert np.isnan(got.vwap).all()  # no volume: no VWAP
    assert np.isnan(got.relative_volume).all()
    assert np.isnan(got.volume_acceleration).all()
    # volume resumes: VWAP becomes defined on that bar
    cs[30] = candle(30, 100, 101, 99, 100, v="5")
    got = ind.compute(Bars.from_candles(cs), quant_cfg())
    assert np.isnan(got.vwap[:30]).all() and got.vwap[30] == pytest.approx(100.0)


def test_volatility_spike_is_reflected_immediately_and_bounded() -> None:
    closes = [100.0] * 30 + [130.0] + [130.0] * 10
    bars = Bars.from_candles(from_closes(closes, spread="0.5"))
    got = ind.compute(bars, quant_cfg())
    tr = 130.5 - 99.5  # the spike bar's true range
    assert got.atr[29] == pytest.approx(1.0)
    assert got.atr[30] == pytest.approx((got.atr[29] * 13 + tr) / 14)  # Wilder weight 1/n
    assert got.relative_volume[30] == pytest.approx(1.0)  # volume unchanged
    assert got.rsi[30] == 100.0
    assert np.isfinite(got.atr[30:]).all()


def test_vwap_anchor_and_reset() -> None:
    # Segment starting at 00:00 UTC: defined; reset at the next midnight.
    cs = [candle(i, 100, 110, 90, 100 + i % 3, v=str(1 + i % 2)) for i in range(300)]
    bars = Bars.from_candles(cs)
    vw = ind.vwap(bars.open_time, bars.turnover, bars.volume)
    t, v = bars.turnover.tolist(), bars.volume.tolist()
    assert vw[0] == pytest.approx(t[0] / v[0])
    assert vw[287] == pytest.approx(sum(t[:288]) / sum(v[:288]))
    assert vw[288] == pytest.approx(t[288] / v[288])  # 00:00 next day: reset
    # Segment starting mid-day: that day is undefined (fail-closed), next day fine.
    mid = Bars.from_candles(cs[10:])
    vw2 = ind.vwap(mid.open_time, mid.turnover, mid.volume)
    assert np.isnan(vw2[: 288 - 10]).all()
    assert vw2[288 - 10] == pytest.approx(t[288] / v[288])


# ------------------------------------------------------------- series and gaps


def test_series_rejects_bad_input() -> None:
    good = random_walk(5, seed=1)
    with pytest.raises(SeriesError):
        Bars.from_candles([])
    with pytest.raises(SeriesError):
        Bars.from_candles([good[1], good[0]])
    with pytest.raises(SeriesError):
        Bars.from_candles([good[0], good[0]])
    with pytest.raises(SeriesError):
        Bars.from_candles([good[0], good[1].model_copy(update={"confirmed": False})])
    with pytest.raises(SeriesError):
        Bars.from_candles([good[0], good[1].model_copy(update={"symbol": "ETHUSDT"})])


def test_missing_candles_split_segments_and_restart_warm_up() -> None:
    a = random_walk(100, seed=3)
    b = shift(random_walk(100, seed=4), timedelta(minutes=5 * 101))  # one bar missing
    bars = Bars.from_candles(a + b)
    assert [(s.start, s.stop) for s in bars.segments] == [(0, 100), (100, 200)]
    got = ind.compute(bars, quant_cfg())
    alone = ind.compute(Bars.from_candles(b), quant_cfg())
    for name in ind.Indicators.names():
        assert same(got.get(name)[100:], alone.get(name).tolist()), name
    assert np.isnan(got.rsi[100:114]).all()  # warm-up restarted after the gap


def test_prefix_invariance_no_lookahead(walk: Bars) -> None:
    full = ind.compute(walk, quant_cfg())
    for k in (1, 2, 15, 27, 60, 201, 333, 599):
        head = ind.compute(walk.head(k), quant_cfg())
        for name in ind.Indicators.names():
            assert same(head.get(name), full.get(name)[:k].tolist(), tol=1e-12), (name, k)


def test_deterministic(walk: Bars) -> None:
    a = ind.compute(walk, quant_cfg())
    b = ind.compute(Bars.from_candles(random_walk(600, seed=7)), quant_cfg())
    for name in ind.Indicators.names():
        assert np.array_equal(a.get(name), b.get(name), equal_nan=True)


def test_at_omits_undefined(walk: Bars) -> None:
    got = ind.compute(walk, quant_cfg())
    assert "ema_trend" not in got.at(10)
    assert set(got.at(599)) == set(ind.Indicators.names())
