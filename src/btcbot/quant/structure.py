"""Market structure (spec §6): swings, BOS/CHoCH, exhaustion, support and
resistance, consolidation, breakouts, previous-day and intraday levels.

One causal pass per gap-free segment. At bar ``i`` the engine sees bars
``<= i`` only and stamps everything it detects or invalidates with the close
of bar ``i``. At the first bar after a gap, everything still active is
invalidated and the state is reset (DECISION_LOG D-031).

The rules are listed in IMPLEMENTATION_PLAN.md (Phase 3 rules table) and
DATA_DICTIONARY.md. Parameters come from ``[quant]``; they are unvalidated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import numpy as np

from btcbot.config.models import QuantConfig
from btcbot.contracts.analysis import (
    StructureEvent,
    StructureEventType,
    StructureZone,
    StructureZoneKind,
    SwingKind,
    SwingPoint,
)
from btcbot.contracts.common import Bias
from btcbot.quant.indicators import Indicators
from btcbot.quant.series import Bars, FloatArray
from btcbot.quant.zones import GAP_CLAUSE, LiveZone, dec, finite

Z = StructureZoneKind


@dataclass(frozen=True, slots=True)
class Swing:
    index: int  # pivot bar
    confirmed_index: int  # bar whose close confirmed it (index + swing_right)
    kind: SwingKind
    price: Decimal
    label: str | None  # HH/LH/EQH or LL/HL/EQL; None for the first one or without ATR

    def contract(self, bars: Bars) -> SwingPoint:
        return SwingPoint(
            kind=self.kind,
            price=self.price,
            pivot_open_time=bars.open_time[self.index],
            confirmed_at=bars.close_time(self.confirmed_index),
            label=self.label,
        )


@dataclass(slots=True)
class LiveEvent:
    type: StructureEventType
    direction: Bias
    level: Decimal
    swing_index: int
    detected: int
    rule_id: str
    invalidation_rule: str
    invalidation_price: Decimal | None
    invalidated: int | None = None

    def check(self, i: int, close: float) -> None:
        if self.invalidated is not None or i <= self.detected or self.invalidation_price is None:
            return
        p = float(self.invalidation_price)
        if (self.direction is Bias.BULLISH and close < p) or (
            self.direction is Bias.BEARISH and close > p
        ):
            self.invalidated = i

    def contract(self, bars: Bars) -> StructureEvent:
        return StructureEvent(
            type=self.type,
            direction=self.direction,
            level=self.level,
            swing_pivot_time=bars.open_time[self.swing_index],
            detected_at=bars.close_time(self.detected),
            rule_id=self.rule_id,
            invalidation_rule=self.invalidation_rule + GAP_CLAUSE,
            invalidation_price=self.invalidation_price,
            invalidated_at=None if self.invalidated is None else bars.close_time(self.invalidated),
        )


@dataclass(frozen=True, slots=True, eq=False)
class StructureResult:
    swings: tuple[Swing, ...]
    events: tuple[tuple[int, StructureEvent], ...]  # (detection bar index, event)
    zones: tuple[StructureZone, ...]
    trend: tuple[Bias, ...]  # trend bias after each bar's close
    intraday_high: FloatArray  # running UTC-day high; NaN if the day's 00:00 bar is missing
    intraday_low: FloatArray


@dataclass(slots=True)
class _State:
    """Per-segment state; rebuilt after every gap."""

    swings_high: list[Swing] = field(default_factory=list)
    swings_low: list[Swing] = field(default_factory=list)
    ref_high: Swing | None = None  # latest confirmed, still unbroken
    ref_low: Swing | None = None
    trend: Bias = Bias.NEUTRAL
    used_for_zone: set[int] = field(default_factory=set)  # pivot indices in S/R clusters
    box: LiveZone | None = None
    last_box_end: int = -1
    pdh: LiveZone | None = None
    pdl: LiveZone | None = None


class _Engine:
    def __init__(self, bars: Bars, ind: Indicators, cfg: QuantConfig) -> None:
        self.b = bars
        self.ind = ind
        self.cfg = cfg
        self.h, self.l, self.c = bars.high, bars.low, bars.close
        self.swings: list[Swing] = []
        self.events: list[LiveEvent] = []
        self.zones: list[LiveZone] = []
        # Active subsets (performance only: invalidated items are never re-checked).
        self._live_z: list[LiveZone] = []
        self._live_e: list[LiveEvent] = []
        self._nz = self._ne = 0
        self.trend: list[Bias] = []
        self.s = _State()

    # ----------------------------------------------------------------- driver
    def run(self) -> StructureResult:
        for seg in self.b.segments:
            if seg.start > 0:
                self._gap_reset(seg.start)
            for i in range(seg.start, seg.stop):
                self._step(i, seg.start)
                self.trend.append(self.s.trend)
        hi, lo = _intraday(self.b)
        return StructureResult(
            swings=tuple(self.swings),
            events=tuple((e.detected, e.contract(self.b)) for e in self.events),
            zones=tuple(z.structure_zone(self.b) for z in self.zones),
            trend=tuple(self.trend),
            intraday_high=hi,
            intraday_low=lo,
        )

    def _sync_live(self) -> None:
        self._live_z = [z for z in self._live_z if z.invalidated is None]
        self._live_z += self.zones[self._nz :]
        self._nz = len(self.zones)
        self._live_e = [e for e in self._live_e if e.invalidated is None]
        self._live_e += [e for e in self.events[self._ne :] if e.invalidation_price is not None]
        self._ne = len(self.events)

    def _gap_reset(self, i: int) -> None:
        self._sync_live()
        for z in self._live_z:
            z.expire(i)
        for e in self._live_e:
            e.invalidated = i
        self.s = _State()

    def _step(self, i: int, start: int) -> None:
        self._invalidate(i)
        self._breaks(i)
        self._confirm_swings(i, start)
        self._consolidation(i, start)
        self._previous_day(i, start)

    # ------------------------------------------------------ 1. invalidations
    def _invalidate(self, i: int) -> None:
        close = float(self.c[i])
        self._sync_live()
        for e in self._live_e:
            e.check(i, close)
        for z in self._live_z:
            if z.check(i):
                self._maybe_breakout(z, i)

    def _maybe_breakout(self, z: LiveZone, i: int) -> None:
        close = float(self.c[i])
        if z.kind in (Z.RESISTANCE, Z.CONSOLIDATION, Z.PREVIOUS_DAY_HIGH) and close > z.hi:
            self._add_breakout(Z.BREAKOUT, z.hi, i, f"close above {z.kind.value}")
        if z.kind in (Z.SUPPORT, Z.CONSOLIDATION, Z.PREVIOUS_DAY_LOW) and close < z.lo:
            self._add_breakout(Z.BREAKDOWN, z.lo, i, f"close below {z.kind.value}")
        if z is self.s.box:
            self.s.box = None
            self.s.last_box_end = i

    def _add_breakout(self, kind: StructureZoneKind, level: Decimal, i: int, why: str) -> None:
        up = kind is Z.BREAKOUT
        lv = float(level)
        self.zones.append(
            LiveZone(
                kind=kind,
                lo=level,
                hi=level,
                detected=i,
                context=Bias.BULLISH if up else Bias.BEARISH,
                rule_id=f"STRUCT.{kind.value}.v1 ({why})",
                invalidation_rule=(
                    "a later close back below the broken level"
                    if up
                    else "a later close back above the broken level"
                ),
                invalidation_price=level,
                breaks=(lambda j: bool(self.c[j] < lv)) if up else (lambda j: bool(self.c[j] > lv)),
            )
        )

    # ------------------------------------------------------- 2. BOS / CHoCH
    def _breaks(self, i: int) -> None:
        s, close = self.s, float(self.c[i])
        if s.ref_high is not None and close > float(s.ref_high.price):
            self._structure_event(i, s.ref_high, Bias.BULLISH, s.swings_low)
            s.ref_high = None
        if s.ref_low is not None and close < float(s.ref_low.price):
            self._structure_event(i, s.ref_low, Bias.BEARISH, s.swings_high)
            s.ref_low = None

    def _structure_event(self, i: int, broken: Swing, d: Bias, opposite: list[Swing]) -> None:
        s = self.s
        against = (d is Bias.BULLISH and s.trend is Bias.BEARISH) or (
            d is Bias.BEARISH and s.trend is Bias.BULLISH
        )
        kind = StructureEventType.CHOCH if against else StructureEventType.BOS
        protected = opposite[-1].price if opposite else None
        side = "low" if d is Bias.BULLISH else "high"
        self.events.append(
            LiveEvent(
                type=kind,
                direction=d,
                level=broken.price,
                swing_index=broken.index,
                detected=i,
                rule_id=f"STRUCT.{kind.value}.v1",
                invalidation_rule=(
                    f"a later close beyond the protected swing {side} "
                    "(latest confirmed opposite swing at detection)"
                ),
                invalidation_price=protected,
            )
        )
        s.trend = d

    # ------------------------------------------------------------ 3. swings
    def _confirm_swings(self, i: int, start: int) -> None:
        left, right = self.cfg.swing_left, self.cfg.swing_right
        p = i - right
        if p - left < start:
            return
        h, lo = self.h, self.l
        atr = float(self.ind.atr[i])
        if h[p] > h[p - left : p].max() and h[p] >= h[p + 1 : i + 1].max():
            self._add_swing(p, i, SwingKind.HIGH, atr)
        if lo[p] < lo[p - left : p].min() and lo[p] <= lo[p + 1 : i + 1].min():
            self._add_swing(p, i, SwingKind.LOW, atr)

    def _add_swing(self, p: int, i: int, kind: SwingKind, atr: float) -> None:
        s = self.s
        high = kind is SwingKind.HIGH
        same = s.swings_high if high else s.swings_low
        price = self.b.high_d[p] if high else self.b.low_d[p]
        label = None
        if same and finite(atr):
            tol = float(self.cfg.equal_tolerance_atr) * atr
            diff = float(price - same[-1].price)
            if abs(diff) <= tol:
                label = "EQH" if high else "EQL"
            elif high:
                label = "HH" if diff > 0 else "LH"
            else:
                label = "HL" if diff > 0 else "LL"
        sw = Swing(index=p, confirmed_index=i, kind=kind, price=price, label=label)
        self._exhaustion(sw, same, i)
        if finite(atr):
            self._sr_zone(sw, same, i, atr)
        same.append(sw)
        self.swings.append(sw)
        if high:
            s.ref_high = sw
        else:
            s.ref_low = sw

    def _exhaustion(self, sw: Swing, same: list[Swing], i: int) -> None:
        if sw.label not in ("HH", "LL") or not same:
            return
        rsi = self.ind.rsi
        now, before = float(rsi[sw.index]), float(rsi[same[-1].index])
        if not (finite(now) and finite(before)):
            return
        d = float(self.cfg.exhaustion_rsi_divergence)
        if sw.label == "HH" and now <= before - d:
            direction, side = Bias.BEARISH, "above"
        elif sw.label == "LL" and now >= before + d:
            direction, side = Bias.BULLISH, "below"
        else:
            return
        self.events.append(
            LiveEvent(
                type=StructureEventType.EXHAUSTION,
                direction=direction,
                level=sw.price,
                swing_index=sw.index,
                detected=i,
                rule_id=(
                    f"STRUCT.EXHAUSTION.v1 (new {sw.label} with RSI {now:.1f} vs {before:.1f})"
                ),
                invalidation_rule=f"a later close {side} the exhaustion extreme",
                invalidation_price=sw.price,
            )
        )

    def _sr_zone(self, sw: Swing, same: list[Swing], i: int, atr: float) -> None:
        high = sw.kind is SwingKind.HIGH
        kind = Z.RESISTANCE if high else Z.SUPPORT
        tol = float(self.cfg.sr_tolerance_atr) * atr
        price = float(sw.price)
        self._sync_live()
        for z in self._live_z:
            if (
                z.kind is kind
                and z.invalidated is None
                and (float(z.lo) - tol <= price <= float(z.hi) + tol)
            ):
                return  # already inside an active zone: no new zone
        recent = same[-self.cfg.sr_swing_lookback :]
        cluster = [
            o
            for o in recent
            if o.index not in self.s.used_for_zone and abs(float(o.price) - price) <= tol
        ]
        if not cluster:
            return
        prices = [o.price for o in cluster] + [sw.price]
        lo, hi = min(prices), max(prices)
        self.s.used_for_zone.update(o.index for o in cluster)
        self.s.used_for_zone.add(sw.index)
        if high:
            inv = hi + dec(tol)
            iv = float(inv)
            breaks = lambda j: bool(self.c[j] > iv)  # noqa: E731
            text = "a later close above the zone top by more than the tolerance"
        else:
            inv = lo - dec(tol)
            iv = float(inv)
            breaks = lambda j: bool(self.c[j] < iv)  # noqa: E731
            text = "a later close below the zone bottom by more than the tolerance"
        self.zones.append(
            LiveZone(
                kind=kind,
                lo=lo,
                hi=hi,
                detected=i,
                context=Bias.BEARISH if high else Bias.BULLISH,
                rule_id=f"STRUCT.{kind.value}.v1 ({len(prices)} swings within {tol:.2f})",
                invalidation_rule=text,
                invalidation_price=inv,
                breaks=breaks,
                touches=len(prices),
            )
        )

    # ----------------------------------------------------- 4. consolidation
    def _consolidation(self, i: int, start: int) -> None:
        n = self.cfg.consolidation_bars
        a = i - n + 1
        atr = float(self.ind.atr[i])
        if self.s.box is not None or a < start or a <= self.s.last_box_end or not finite(atr):
            return
        top, bottom = float(self.h[a : i + 1].max()), float(self.l[a : i + 1].min())
        if top - bottom > float(self.cfg.consolidation_max_range_atr) * atr:
            return
        lo = min(self.b.low_d[a : i + 1])
        hi = max(self.b.high_d[a : i + 1])
        flo, fhi = float(lo), float(hi)
        box = LiveZone(
            kind=Z.CONSOLIDATION,
            lo=lo,
            hi=hi,
            detected=i,
            context=Bias.NEUTRAL,
            rule_id=f"STRUCT.CONSOLIDATION.v1 ({n} bars within {top - bottom:.2f})",
            invalidation_rule="a later close outside the box",
            invalidation_price=None,
            breaks=lambda j: bool(self.c[j] > fhi or self.c[j] < flo),
        )
        self.zones.append(box)
        self.s.box = box

    # ---------------------------------------------- 5. previous UTC day H/L
    def _previous_day(self, i: int, start: int) -> None:
        close_t = self.b.close_time(i).astimezone(UTC)
        if close_t.time() != datetime.min.time():
            return
        per_day = int(timedelta(days=1) / self.b.timeframe.duration)
        d0 = i - per_day + 1
        if d0 < start:
            return  # the whole day is not in this segment: no level (fail-closed)
        s = self.s
        for old in (s.pdh, s.pdl):
            if old is not None:
                old.expire(i)  # superseded by the new day's level
        hi = max(self.b.high_d[d0 : i + 1])
        lo = min(self.b.low_d[d0 : i + 1])
        fhi, flo = float(hi), float(lo)
        s.pdh = LiveZone(
            kind=Z.PREVIOUS_DAY_HIGH,
            lo=hi,
            hi=hi,
            detected=i,
            context=Bias.BEARISH,
            rule_id="STRUCT.PREVIOUS_DAY_HIGH.v1",
            invalidation_rule="a later bar trades above it, or the next UTC day replaces it",
            invalidation_price=hi,
            breaks=lambda j: bool(self.h[j] > fhi),
        )
        s.pdl = LiveZone(
            kind=Z.PREVIOUS_DAY_LOW,
            lo=lo,
            hi=lo,
            detected=i,
            context=Bias.BULLISH,
            rule_id="STRUCT.PREVIOUS_DAY_LOW.v1",
            invalidation_rule="a later bar trades below it, or the next UTC day replaces it",
            invalidation_price=lo,
            breaks=lambda j: bool(self.l[j] < flo),
        )
        self.zones += [s.pdh, s.pdl]


def _intraday(bars: Bars) -> tuple[FloatArray, FloatArray]:
    hi = np.full(len(bars), np.nan)
    lo = np.full(len(bars), np.nan)
    for seg in bars.segments:
        day = None
        anchored = False
        run_h = run_l = np.nan
        for i in range(seg.start, seg.stop):
            t = bars.open_time[i].astimezone(UTC)
            if t.date() != day:
                day = t.date()
                anchored = t.time() == datetime.min.time()
                run_h, run_l = -np.inf, np.inf
            run_h = max(run_h, float(bars.high[i]))
            run_l = min(run_l, float(bars.low[i]))
            if anchored:
                hi[i], lo[i] = run_h, run_l
    return hi, lo


def analyse_structure(bars: Bars, ind: Indicators, cfg: QuantConfig) -> StructureResult:
    return _Engine(bars, ind, cfg).run()
