"""Synthetic multi-symbol, multi-timeframe data for the Phase 4 tests (test-only)."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from btcbot.btc_influence.engine import BtcInfluenceEngine, Key
from btcbot.config.loader import load_config
from btcbot.config.models import BtcInfluenceConfig, RegimeConfig
from btcbot.contracts import Candle
from btcbot.contracts.common import Timeframe
from btcbot.data.resample import resample
from btcbot.quant.analysis import Analysis, analyse
from btcbot.quant.series import Bars
from tests.quant_helpers import START, quant_cfg

TFS = (Timeframe.M15, Timeframe.H1, Timeframe.H4)


def regime_fast() -> RegimeConfig:
    """Shorter volatility window so tests need fewer bars (warm-up 49 4H bars)."""
    return load_config().config.regime.model_copy(update={"volatility_lookback": 20})


def btc_cfg(**over: object) -> BtcInfluenceConfig:
    base = load_config().config.btc_influence
    return base.model_copy(update=over) if over else base


def returns(n: int, seed: int, drift: float = 0.0, sigma: float = 0.001) -> list[float]:
    rng = random.Random(seed)
    return [rng.gauss(drift, sigma) for _ in range(n)]


def candles_from_returns(
    symbol: str, rets: Sequence[float], start_price: float, seed: int, skip: set[int] | None = None
) -> list[Candle]:
    rng = random.Random(seed)
    out: list[Candle] = []
    price = start_price
    q = Decimal("0.01")
    prev = Decimal(str(round(price, 2)))
    for i, r in enumerate(rets):
        price *= math.exp(r)
        close = Decimal(str(round(price, 2)))
        wick = Decimal(str(round(price * abs(rng.gauss(0, 0.0004)), 2)))
        hi = max(prev, close) + wick
        lo = min(prev, close) - wick
        vol = Decimal(rng.randint(50, 150))
        ts = START + (i + 1) * Timeframe.M5.duration
        if not skip or i not in skip:
            out.append(
                Candle(
                    symbol=symbol,
                    timeframe=Timeframe.M5,
                    open_time=START + i * Timeframe.M5.duration,
                    open=prev,
                    high=hi,
                    low=lo,
                    close=close,
                    volume=vol,
                    turnover=(vol * close).quantize(q),
                    confirmed=True,
                    source="bybit.archive",
                    source_ts=ts,
                    ingest_ts=ts,
                )
            )
        prev = close
    return out


def all_timeframes(c5: list[Candle]) -> dict[Timeframe, list[Candle]]:
    end = c5[-1].close_time
    out = {Timeframe.M5: c5}
    for tf in TFS:
        out[tf] = resample(c5, tf, end, end)
    return out


def analyses_for(symbols: dict[str, list[Candle]]) -> dict[Key, Analysis]:
    q = quant_cfg()
    out: dict[Key, Analysis] = {}
    for sym, c5 in symbols.items():
        for tf, cs in all_timeframes(c5).items():
            if cs:
                out[(sym, tf)] = analyse(Bars.from_candles(cs), q)
    return out


def truncate(analyses: dict[Key, Analysis], t: datetime) -> dict[Key, Analysis]:
    q = quant_cfg()
    out: dict[Key, Analysis] = {}
    for k, a in analyses.items():
        head = a.bars.upto(t)
        if len(head):
            out[k] = analyse(head, q)
    return out


def engine(analyses: dict[Key, Analysis], **over: object) -> BtcInfluenceEngine:
    return BtcInfluenceEngine(analyses, quant_cfg(), regime_fast(), btc_cfg(**over))
