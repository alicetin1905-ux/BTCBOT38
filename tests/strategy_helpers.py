"""Hand-made market situations for the Phase 8 tests (synthetic, test-only).

Every situation is a list of 5M candles. The higher timeframes are resampled from them
and go through the real analysis, so the strategies see real structures.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from functools import lru_cache
from typing import Any

from btcbot.config.loader import load_config
from btcbot.config.models import AppConfig
from btcbot.contracts import Candle
from btcbot.contracts.analysis import (
    BTCInfluenceAssessment,
    ExecutionQuality,
    MarketRegime,
    MicrostructureAssessment,
    RegimeLabel,
)
from btcbot.contracts.common import Direction, Side, Timeframe
from btcbot.data.resample import resample
from btcbot.quant.analysis import analyse
from btcbot.quant.series import Bars
from btcbot.strategies.base import Module
from btcbot.strategies.context import Frame, History, StrategyContext
from tests.quant_helpers import START, candle

SYM = "BTCUSDT"
STUDY = frozenset({Module.MICROSTRUCTURE, Module.EVENT_RISK})
Bar = tuple[float, float, float, float, float]  # open, high, low, close, volume
TFS = (Timeframe.M15, Timeframe.M30, Timeframe.H1, Timeframe.H4)


def cfg(**sections: dict[str, Any]) -> AppConfig:
    """The default settings with changed values, validated again."""
    raw = load_config().config.model_dump()
    for name, over in sections.items():
        node = raw
        *path, last = name.split("__")
        for k in path:
            node = node[k]
        node[last] = {**node[last], **over}
    return AppConfig.model_validate(raw)


def moves(points: Sequence[tuple[int, float]], wick: float = 0.4, volume: float = 10) -> list[Bar]:
    """Straight lines through (bar, price) with small, regular alternations."""
    out: list[Bar] = []
    for (a, p), (b, q) in itertools.pairwise(points):
        for k in range(a, b):
            o = p + (q - p) * (k - a) / (b - a)
            c = p + (q - p) * (k + 1 - a) / (b - a)
            out.append((o, max(o, c) + wick, min(o, c) - wick, c, volume))
    return out


def candles(bars: Sequence[Bar]) -> list[Candle]:
    out = []
    for i, b in enumerate(bars):
        o, h, lo, c, v = (round(x, 4) for x in b)
        out.append(candle(i, o, h, lo, c, v))
    return out


def mirror(bars: Sequence[Bar], around: float = 1000) -> list[Bar]:
    """The same situation upside down."""
    m = 2 * around
    return [(m - o, m - lo, m - h, m - c, v) for o, h, lo, c, v in bars]


@lru_cache(maxsize=64)
def _history(bars: tuple[Bar, ...]) -> History:
    c5, c = candles(bars), cfg()
    end = c5[-1].close_time
    by_tf = {Timeframe.M5: c5, **{tf: resample(c5, tf, end, end) for tf in TFS}}
    return History(
        {(SYM, tf): analyse(Bars.from_candles(x), c.quant) for tf, x in by_tf.items() if x}, c
    )


@lru_cache(maxsize=64)
def _leader(bars: tuple[Bar, ...]) -> Frame | None:
    c5 = candles(bars)
    end = c5[-1].close_time
    x = resample(c5, Timeframe.H1, end, end)
    if not x:
        return None
    t = x[-1].close_time
    return (
        History({("BTCUSDT", Timeframe.H1): analyse(Bars.from_candles(x), cfg().quant)}, cfg())
        .at("ETHUSDT", t, lambda d: None)
        .leader
    )


def leader(bars: Sequence[Bar], factor: float = 4) -> Frame | None:
    """Bitcoin beside a coin: quiet waves of its own, and in the last closed 1H candle
    ``factor`` ATR in the direction of the coin."""
    n = len(bars) // 12 * 12
    out = wave(n, 1000, 3, 48)
    if n >= 24:
        up = 1 if bars[n - 1][3] > bars[n - 12][0] else -1
        step = up * factor * 4 / 12
        p = out[n - 13][3]
        for k in range(12):
            q = p + step
            out[n - 12 + k] = (p, max(p, q) + 0.5, min(p, q) - 0.5, q, 10)
            p = q
    return _leader(tuple(out))


def history(bars: Sequence[Bar]) -> History:
    return _history(tuple(bars))


def btc_view(d: Direction, t: Any, **over: Any) -> BTCInfluenceAssessment:
    base: dict[str, Any] = {
        "as_of": t,
        "target_symbol": SYM,
        "direction_evaluated": d,
        "stance": "SUPPORTIVE",
        "score": 70,
        "requires_additional_confirmation": False,
        "btc_shock_detected": False,
        "reasons": ("synthetic",),
    }
    return BTCInfluenceAssessment.model_validate({**base, **over})


def regime(t: Any, primary: str, *secondary: str) -> MarketRegime:
    return MarketRegime(
        symbol=SYM,
        timeframe=Timeframe.H4,
        as_of=t,
        primary=RegimeLabel(primary),
        secondary=tuple(RegimeLabel(x) for x in secondary),
        features={},
        reasons=("synthetic",),
    )


def context(
    bars: Sequence[Bar],
    primary: str = "RANGE",
    *secondary: str,
    btc: Mapping[str, Any] | None = None,
    **over: Any,
) -> StrategyContext:
    """The situation at the close of the last bar, in the given 4H regime."""
    h = history(bars)
    t = START + len(bars) * timedelta(minutes=5)
    ctx = h.at(SYM, t, lambda d: btc_view(d, t, **(btc or {})))
    given = {"leader": leader(bars), **over}
    return replace(ctx, regime=regime(t, primary, *secondary), missing=(), **given)


def flow(t: Any, mid: float, lean: float = 0.6, **over: Any) -> MicrostructureAssessment:
    """A healthy live book whose order flow leans up (positive) or down."""
    costs = [
        ExecutionQuality(
            symbol=SYM,
            as_of=t,
            side=side,
            notional_usdt=Decimal(2000),
            complete=True,
            levels_used=1,
            average_price=Decimal(str(mid)),
            spread_cost_bps=0.5,
            slippage_bps=0.1,
            impact_bps=0.1,
            total_cost_bps=0.6,
            depth_share=0.01,
            adequate=True,
            reasons=("synthetic",),
        )
        for side in (Side.BUY, Side.SELL)
    ]
    base: dict[str, Any] = {
        "symbol": SYM,
        "as_of": t,
        "state": "BUY_PRESSURE" if lean > 0 else "SELL_PRESSURE",
        "book_synchronised": True,
        "quality_score": 80,
        "mid_price": Decimal(str(mid)),
        "spread_bps": 1.0,
        "cvd": Decimal(1000 if lean > 0 else -1000),
        "execution": tuple(costs),
        "features": {
            "pressure": lean,
            "imbalance_mean": lean,
            "flow_short_delta": lean,
            "flow_long_delta": lean,
            "spread_vs_median": 1.0,
            "bid_depth_vs_median": 1.0,
            "ask_depth_vs_median": 1.0,
        },
        "reasons": ("synthetic",),
    }
    return MicrostructureAssessment.model_validate({**base, **over})


# ------------------------------------------------------------------ situations
def wave(n: int, base: float, height: float, period: int, slope: float = 0) -> list[Bar]:
    """A regular wave. Starts and ends each period at its base line."""

    def p(k: int) -> float:
        return base + slope * k + height * math.sin(2 * math.pi * k / period)

    return [
        (p(k), max(p(k), p(k + 1)) + 0.5, min(p(k), p(k + 1)) - 0.5, p(k + 1), 10) for k in range(n)
    ]


def breakout_long(first_day: bool = True) -> list[Bar]:
    """Day 1 trades 990.5-1010.5-ish; on day 2 at 08:00 a 15M bar closes above on volume,
    price reaches 1016, falls back to 1012.4 and turns up again."""
    quiet = wave(288, 1000, 10, 48) + wave(90, 1000, 6, 48)
    if not first_day:  # no previous day, but an intraday high of 05:00
        quiet = wave(96, 1000, 10, 48)
    p = quiet[-1][3]
    up = [(p, 1007.5, p - 0.5, 1007, 12), (1007, 1010, 1006.5, 1009.5, 12)]
    up += [(1009.5, 1010.2, 1008.8, 1009.8, 12), (1009.8, 1010.4, 1009, 1009.9, 12)]
    up += [(1009.9, 1010.4, 1009.2, 1009.7, 12), (1009.7, 1010.4, 1009.2, 1010, 12)]
    out = [(1010, 1013, 1009.8, 1012.8, 60), (1012.8, 1015.5, 1012.5, 1015.2, 60)]
    out += [(1015.2, 1018, 1015, 1017.8, 60)]
    back = [(1017.8, 1020, 1017.5, 1019.4, 30), (1019.4, 1019.5, 1016.4, 1016.6, 15)]
    back += [(1016.6, 1016.9, 1015.2, 1015.4, 12), (1015.4, 1015.7, 1015, 1015.1, 10)]
    turn = [(1015.1, 1016.1, 1015.05, 1016, 40)]
    return quiet + up + out + back + turn


def sweep_long() -> list[Bar]:
    """Equal lows at 990, a stop run to 985 that closes back, a strong move up through the
    last lower high, and a 5M confirmation."""
    base = moves([(0, 1000), (60, 1004), (90, 996), (120, 1003), (150, 991)], wick=1)
    base += moves([(0, 991), (24, 998), (54, 991), (66, 994.5), (78, 991)], wick=1)
    run = [(991, 991.3, 987, 987.5, 40), (987.5, 988, 985, 986, 60), (986, 988, 985.6, 987.6, 40)]
    run += [(987.6, 989.4, 987.4, 989, 30), (989, 990.4, 988.8, 990, 20)]
    run += [(990, 991.2, 989.8, 991, 20)]
    up = [(991, 992.9, 990.8, 992.7, 60), (992.7, 994.6, 992.5, 994.4, 60)]
    up += [(994.4, 995.8, 994.2, 995.6, 60)]
    return base + run + up


def _rise(waves: int, bars: int, step: float, height: float) -> list[Bar]:
    """Waves that each end ``step`` higher, after a dip of ``height - step``."""
    top = bars * 5 // 8
    return [
        b
        for k in range(waves)
        for b in moves(
            [(0, 900 + step * k), (top, 900 + step * k + height), (bars, 900 + step * (k + 1))]
        )
    ]


def momentum_long() -> list[Bar]:
    """A steady rise, hours of trading within 5 points, and a strong 15M close out of it."""
    rise = _rise(14, 72, 8, 14)
    p = rise[-1][3]
    box = [b for _ in range(8) for b in moves([(0, p), (3, p + 2), (9, p - 2), (12, p)])]
    out = [(p, p + 1.8, p - 0.3, p + 1.6, 60), (p + 1.6, p + 3.4, p + 1.5, p + 3.2, 60)]
    return rise + box + [*out, (p + 3.2, p + 4.8, p + 3, p + 4.6, 60)]


def trend_long() -> list[Bar]:
    """Ten days of rising waves; the last dip to the 30M average turns up again."""
    rise = _rise(32, 96, 6, 14)
    p = rise[-1][3]
    return rise + moves([(0, p), (5, p + 2.6)]) + [(p + 2.6, p + 5.4, p + 2.5, p + 5.2, 20)]


def drift_long() -> list[Bar]:
    """Thirty days: down for three weeks, up in the last, and the 4H candle that has just closed
    is the first above the price of four weeks ago."""
    points = [(0, 1000.0), (576, 1000.0), (6000, 960.0), (8592, 992.0), (8640, 1006.0)]
    out: list[Bar] = []
    for i, (o, _, _, c, v) in enumerate(moves(points)):
        a, b = (6 * math.sin(2 * math.pi * k / 48) for k in (i, i + 1))
        out.append((o + a, max(o + a, c + b) + 0.4, min(o + a, c + b) - 0.4, c + b, v))
    p = out[-1][3]
    return [*out, (p, p + 0.5, p - 0.6, p - 0.4, 10), (p - 0.4, p + 1.6, p - 0.5, p + 1.5, 40)]


def superflip_long() -> list[Bar]:
    """Rising for eleven days, a setback that turns Supertrend on 1H, and an hour that turns it
    back while the price is above the long average."""
    out = _rise(27, 120, 6, 10)
    p = out[-1][3]
    out += moves([(0, p), (120, p - 38), (156, p - 36)])
    out += moves([(0, p - 36), (12, p - 6)], volume=30)
    q = out[-1][3]
    return [*out, (q, q + 0.5, q - 0.6, q - 0.4, 10), (q - 0.4, q + 1.6, q - 0.5, q + 1.5, 60)]


def chandelier_long() -> list[Bar]:
    """Sixteen days down, then up until the 4H close that turns the Chandelier Exit to LONG."""
    points = [(0, 1000.0), (4608, 920.0), (4608 + 12 * 48, 992.0)]
    out: list[Bar] = []
    for i, (o, _, _, c, v) in enumerate(moves(points)):
        a, b = (5 * math.sin(2 * math.pi * k / 48) for k in (i, i + 1))
        out.append((o + a, max(o + a, c + b) + 0.4, min(o + a, c + b) - 0.4, c + b, v))
    out = out[: 4608 + 7 * 48]
    p = out[-1][3]
    return [*out, (p, p + 0.5, p - 0.6, p - 0.4, 10), (p - 0.4, p + 1.6, p - 0.5, p + 1.5, 40)]


def follow_long() -> list[Bar]:
    """Ten days of waves; in the last hour the coin rises a little, Bitcoin a lot."""
    out = wave(2880, 1000, 6, 96)
    p = out[-1][3]
    out += moves([(0, p), (12, p + 1.5)])
    p = out[-1][3]
    return [*out, (p, p + 0.5, p - 0.6, p - 0.4, 10), (p - 0.4, p + 1.6, p - 0.5, p + 1.5, 40)]


def atlas_long() -> list[Bar]:
    """Twenty-four days of waves, a setback, and a rise whose fourth 2H candle brings the score
    of ATLAS into the LONG zone."""
    out = wave(24 * 288, 1000, 6, 96)
    p = out[-1][3]
    out += moves([(0, p), (96, p - 16)]) + moves([(0, p - 16), (96, p)], volume=30)
    p = out[-1][3]
    return [*out, (p, p + 0.5, p - 0.6, p - 0.4, 10), (p - 0.4, p + 1.6, p - 0.5, p + 1.5, 60)]
