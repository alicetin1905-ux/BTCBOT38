"""Single entry point: indicators + structure + SMC for one series, with
point-in-time views.

``Analysis.as_of(t)`` returns exactly what an observer had at time ``t``:
only bars closed by ``t``, only structures detected by ``t``, and
invalidations that happened after ``t`` are undone. The lookahead tests
check ``analyse(bars.head(k)).as_of(T) == analyse(bars).as_of(T)``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

import numpy as np

from btcbot.config.models import QuantConfig
from btcbot.contracts.analysis import (
    LiquidityLevel,
    MarketStructure,
    StructureEvent,
    StructureZone,
    StructureZoneKind,
    SwingPoint,
)
from btcbot.contracts.common import Bias, Timeframe
from btcbot.quant.indicators import Indicators, compute
from btcbot.quant.series import Bars
from btcbot.quant.smc import SmcResult, analyse_smc
from btcbot.quant.structure import StructureResult, analyse_structure
from btcbot.quant.zones import finite


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Point-in-time state. ``index`` is the last closed bar at ``as_of``."""

    symbol: str
    timeframe: Timeframe
    as_of: datetime
    index: int
    bar_open_time: datetime
    in_segment_bars: int  # closed bars since the last gap (warm-up context)
    indicators: tuple[tuple[str, float], ...]  # defined values only
    intraday_high: float | None
    intraday_low: float | None
    trend: Bias
    swings: tuple[SwingPoint, ...]
    events: tuple[StructureEvent, ...]
    zones: tuple[StructureZone, ...]
    liquidity: tuple[LiquidityLevel, ...]

    def indicator(self, name: str) -> float | None:
        return dict(self.indicators).get(name)

    @property
    def active_zones(self) -> tuple[StructureZone, ...]:
        return tuple(z for z in self.zones if z.is_valid)

    @property
    def active_liquidity(self) -> tuple[LiquidityLevel, ...]:
        return tuple(z for z in self.liquidity if z.is_valid)


@dataclass(frozen=True, slots=True, eq=False)
class Analysis:
    bars: Bars
    indicators: Indicators
    structure: StructureResult
    smc: SmcResult

    def index_at(self, t: datetime) -> int | None:
        """Last bar closed at or before ``t``."""
        k = self.bars.closed_by(t)
        return k - 1 if k else None

    def as_of(self, t: datetime, *, levels: bool = True) -> Snapshot | None:
        """``levels=False`` leaves out swings, events, zones and liquidity, which take nearly
        all of the time: for a reader of indicators and trend only."""
        i = self.index_at(t)
        if i is None:
            return None
        b = self.bars
        seg = b.segment_of(i)
        hi = float(self.structure.intraday_high[i])
        lo = float(self.structure.intraday_low[i])
        st = self.structure
        seen = Snapshot(
            symbol=b.symbol,
            timeframe=b.timeframe,
            as_of=t,
            index=i,
            bar_open_time=b.open_time[i],
            in_segment_bars=i - seg.start + 1,
            indicators=tuple(sorted(self.indicators.at(i).items())),
            intraday_high=hi if finite(hi) else None,
            intraday_low=lo if finite(lo) else None,
            trend=self.structure.trend[i],
            swings=(),
            events=(),
            zones=(),
            liquidity=(),
        )
        if not levels:
            return seen
        return replace(
            seen,
            swings=tuple(s.contract(b) for s in st.swings if s.confirmed_index <= i),
            events=tuple(e2 for _, e in st.events if (e2 := e.as_of(t)) is not None),
            zones=tuple(z2 for z in st.zones if (z2 := z.as_of(t)) is not None),
            liquidity=tuple(lv2 for lv in self.smc.levels if (lv2 := lv.as_of(t)) is not None),
        )

    def market_structure(self, t: datetime, max_swings: int = 20) -> MarketStructure | None:
        """The §6 contract at ``t`` (latest swings; nearest valid S/R edges)."""
        snap = self.as_of(t)
        if snap is None:
            return None
        sup = [z.price_high for z in snap.active_zones if z.kind is StructureZoneKind.SUPPORT]
        res = [z.price_low for z in snap.active_zones if z.kind is StructureZoneKind.RESISTANCE]
        return MarketStructure(
            symbol=snap.symbol,
            timeframe=snap.timeframe,
            as_of=t,
            swings=snap.swings[-max_swings:],
            events=tuple(e for e in snap.events if e.invalidated_at is None),
            trend_bias=snap.trend,
            support_levels=tuple(sorted(sup, reverse=True)),
            resistance_levels=tuple(sorted(res)),
        )


def analyse(bars: Bars, cfg: QuantConfig, *, smc: bool = True, structure: bool = True) -> Analysis:
    """``smc=False`` leaves out order blocks and other liquidity, half of the time: only for a
    reader that never asks for them. ``structure=False`` leaves out swings, zones and trend too,
    nearly all of the time: only for a reader of candles and indicators."""
    ind = compute(bars, cfg)
    if not structure:
        nothing = np.full(len(bars), np.nan)
        none = StructureResult((), (), (), (Bias.NEUTRAL,) * len(bars), nothing, nothing)
        return Analysis(bars=bars, indicators=ind, structure=none, smc=SmcResult((), ()))
    st = analyse_structure(bars, ind, cfg)
    levels = analyse_smc(bars, ind, st, cfg) if smc else SmcResult((), ())
    return Analysis(bars=bars, indicators=ind, structure=st, smc=levels)
