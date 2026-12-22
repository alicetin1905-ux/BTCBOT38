"""Smart-money-concept structures (spec §7) with explicit, testable rules.

Same causal, per-segment model as :mod:`btcbot.quant.structure`: at bar
``i`` only bars ``<= i`` are used; detection and invalidation are stamped
with the close of the bar that caused them; a data gap invalidates
everything still active and resets the state (D-031).

``directional_context`` is the side the zone favours: buy-side liquidity
and equal highs draw price up (BULLISH); a sweep of buy-side liquidity is
BEARISH; bullish FVG / order block / displacement / discount are BULLISH.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from btcbot.config.models import QuantConfig
from btcbot.contracts.analysis import LiquidityKind, LiquidityLevel, StructureEventType, SwingKind
from btcbot.contracts.common import Bias
from btcbot.quant.indicators import Indicators
from btcbot.quant.series import Bars, FloatArray
from btcbot.quant.structure import StructureResult, Swing
from btcbot.quant.zones import Breaks, LiveZone, finite

K = LiquidityKind


@dataclass(frozen=True, slots=True, eq=False)
class SmcResult:
    levels: tuple[LiquidityLevel, ...]
    displacement_bars: tuple[int, ...]  # bar indices (for order blocks and reporting)


@dataclass(slots=True)
class _State:
    last_high: Swing | None = None
    last_low: Swing | None = None
    bsl: list[LiveZone] = field(default_factory=list)  # active buy-side levels
    ssl: list[LiveZone] = field(default_factory=list)
    eq_of: dict[int, LiveZone] = field(default_factory=dict)  # swing pivot -> EQH/EQL zone
    pooled: set[int] = field(default_factory=set)  # pivots already in a pool
    displacements: list[tuple[int, Bias]] = field(default_factory=list)
    pd_pair: tuple[LiveZone, LiveZone] | None = None


class _Engine:
    def __init__(self, bars: Bars, ind: Indicators, st: StructureResult, cfg: QuantConfig) -> None:
        self.b, self.ind, self.cfg = bars, ind, cfg
        self.o, self.h, self.l, self.c = bars.open, bars.high, bars.low, bars.close
        self.zones: list[LiveZone] = []
        self._live: list[LiveZone] = []  # active subset (performance only)
        self._n = 0
        self.disp_all: list[int] = []
        self.s = _State()
        self.swings_at: dict[int, list[Swing]] = {}
        for sw in st.swings:
            self.swings_at.setdefault(sw.confirmed_index, []).append(sw)
        self.events_at: dict[int, list[Bias]] = {}
        for idx, ev in st.events:
            if ev.type in (StructureEventType.BOS, StructureEventType.CHOCH):
                self.events_at.setdefault(idx, []).append(ev.direction)

    def run(self) -> SmcResult:
        for seg in self.b.segments:
            if seg.start > 0:
                for z in self._sync_live():
                    z.expire(seg.start)
                self.s = _State()
            for i in range(seg.start, seg.stop):
                self._invalidate_and_sweep(i)
                self._displacement(i, seg.start)
                self._fvg(i, seg.start)
                self._order_blocks(i, seg.start)
                for sw in self.swings_at.get(i, ()):
                    self._on_swing(sw, i)
        return SmcResult(
            levels=tuple(z.liquidity_level(self.b) for z in self.zones),
            displacement_bars=tuple(self.disp_all),
        )

    def _sync_live(self) -> list[LiveZone]:
        self._live = [z for z in self._live if z.invalidated is None] + self.zones[self._n :]
        self._n = len(self.zones)
        return self._live

    def _add(self, z: LiveZone) -> LiveZone:
        self.zones.append(z)
        return z

    # ----------------------------------------- invalidation, sweeps (stop runs)
    def _invalidate_and_sweep(self, i: int) -> None:
        s, hi, lo, close = self.s, float(self.h[i]), float(self.l[i]), float(self.c[i])
        swept_up = [
            z for z in s.bsl if z.invalidated is None and z.detected < i and float(z.hi) < hi
        ]
        swept_dn = [
            z for z in s.ssl if z.invalidated is None and z.detected < i and float(z.lo) > lo
        ]
        for z in self._sync_live():
            z.check(i)
        back_up = [z.hi for z in swept_up if close < float(z.hi)]
        if back_up:
            level, extreme = max(back_up), self.b.high_d[i]
            fx = float(extreme)
            self._add(
                LiveZone(
                    kind=K.LIQUIDITY_SWEEP,
                    lo=level,
                    hi=extreme,
                    detected=i,
                    context=Bias.BEARISH,
                    rule_id="SMC.SWEEP.v1 (traded above buy-side liquidity, closed back below)",
                    invalidation_rule="a later close above the sweep extreme",
                    invalidation_price=extreme,
                    breaks=lambda j: bool(self.c[j] > fx),
                )
            )
        back_dn = [z.lo for z in swept_dn if close > float(z.lo)]
        if back_dn:
            level, extreme = min(back_dn), self.b.low_d[i]
            fx = float(extreme)
            self._add(
                LiveZone(
                    kind=K.LIQUIDITY_SWEEP,
                    lo=extreme,
                    hi=level,
                    detected=i,
                    context=Bias.BULLISH,
                    rule_id="SMC.SWEEP.v1 (traded below sell-side liquidity, closed back above)",
                    invalidation_rule="a later close below the sweep extreme",
                    invalidation_price=extreme,
                    breaks=lambda j: bool(self.c[j] < fx),
                )
            )
        s.bsl = [z for z in s.bsl if z.invalidated is None]
        s.ssl = [z for z in s.ssl if z.invalidated is None]

    # ------------------------------------------------------------ displacement
    def _displacement(self, i: int, start: int) -> None:
        if i - 1 < start:
            return
        atr_prev = float(self.ind.atr[i - 1])
        body = float(self.ind.body_ratio[i])
        rng = float(self.h[i] - self.l[i])
        if not (finite(atr_prev) and finite(body)) or atr_prev <= 0:
            return
        if rng < float(self.cfg.displacement_range_atr) * atr_prev:
            return
        if body < float(self.cfg.displacement_min_body_ratio):
            return
        up = self.c[i] > self.o[i]
        op = self.b.open_d[i]
        fo = float(op)
        d = Bias.BULLISH if up else Bias.BEARISH
        self._add(
            LiveZone(
                kind=K.DISPLACEMENT,
                lo=self.b.low_d[i],
                hi=self.b.high_d[i],
                detected=i,
                context=d,
                rule_id=f"SMC.DISPLACEMENT.v1 (range {rng / atr_prev:.2f} ATR, body {body:.2f})",
                invalidation_rule=f"a later close {'below' if up else 'above'} the candle open",
                invalidation_price=op,
                breaks=(lambda j: bool(self.c[j] < fo)) if up else (lambda j: bool(self.c[j] > fo)),
            )
        )
        self.s.displacements.append((i, d))
        self.disp_all.append(i)

    # ------------------------------------------------------------------- FVG
    def _fvg(self, i: int, start: int) -> None:
        if i - 2 < start:
            return
        atr = float(self.ind.atr[i])
        if not finite(atr):
            return
        min_gap = float(self.cfg.fvg_min_size_atr) * atr
        h, lo, b = self.h, self.l, self.b
        if lo[i] > h[i - 2] and float(lo[i] - h[i - 2]) >= min_gap:
            zlo, zhi = b.high_d[i - 2], b.low_d[i]
            f = float(zlo)
            self._add(
                LiveZone(
                    kind=K.FAIR_VALUE_GAP,
                    lo=zlo,
                    hi=zhi,
                    detected=i,
                    context=Bias.BULLISH,
                    rule_id="SMC.FVG.v1 (low[i] > high[i-2])",
                    invalidation_rule="a later close below the gap",
                    invalidation_price=zlo,
                    breaks=lambda j: bool(self.c[j] < f),
                )
            )
        if h[i] < lo[i - 2] and float(lo[i - 2] - h[i]) >= min_gap:
            zlo, zhi = b.high_d[i], b.low_d[i - 2]
            f = float(zhi)
            self._add(
                LiveZone(
                    kind=K.FAIR_VALUE_GAP,
                    lo=zlo,
                    hi=zhi,
                    detected=i,
                    context=Bias.BEARISH,
                    rule_id="SMC.FVG.v1 (high[i] < low[i-2])",
                    invalidation_rule="a later close above the gap",
                    invalidation_price=zhi,
                    breaks=lambda j: bool(self.c[j] > f),
                )
            )

    # ----------------------------------------------------------- order blocks
    def _order_blocks(self, i: int, start: int) -> None:
        for d in self.events_at.get(i, ()):
            up = d is Bias.BULLISH
            first = max(start, i - self.cfg.order_block_lookback)
            j = next(
                (
                    k
                    for k in range(i - 1, first - 1, -1)
                    if (self.c[k] < self.o[k] if up else self.c[k] > self.o[k])
                ),
                None,
            )
            if j is None:
                continue
            if not any(j < k <= i and dd is d for k, dd in self.s.displacements):
                continue
            zlo, zhi = self.b.low_d[j], self.b.high_d[j]
            f = float(zlo) if up else float(zhi)
            self._add(
                LiveZone(
                    kind=K.ORDER_BLOCK,
                    lo=zlo,
                    hi=zhi,
                    detected=i,
                    context=d,
                    rule_id=(
                        f"SMC.ORDER_BLOCK.v1 (last {'bearish' if up else 'bullish'} candle "
                        f"{i - j} bar(s) before a {d.value.lower()} break with displacement)"
                    ),
                    invalidation_rule=f"a later close {'below' if up else 'above'} the block",
                    invalidation_price=zlo if up else zhi,
                    breaks=_close_below(self.c, f) if up else _close_above(self.c, f),
                )
            )

    # ------------------------------------------- swing-based liquidity levels
    def _on_swing(self, sw: Swing, i: int) -> None:
        s = self.s
        high = sw.kind is SwingKind.HIGH
        f = float(sw.price)
        lvl = self._add(
            LiveZone(
                kind=K.BUY_SIDE_LIQUIDITY if high else K.SELL_SIDE_LIQUIDITY,
                lo=sw.price,
                hi=sw.price,
                detected=i,
                context=Bias.BULLISH if high else Bias.BEARISH,
                rule_id=f"SMC.{'BSL' if high else 'SSL'}.v1 (unswept confirmed swing)",
                invalidation_rule=f"a later bar trades {'above' if high else 'below'} the level",
                invalidation_price=sw.price,
                breaks=(lambda j: bool(self.h[j] > f)) if high else (lambda j: bool(self.l[j] < f)),
            )
        )
        (s.bsl if high else s.ssl).append(lvl)
        prev = s.last_high if high else s.last_low
        if prev is not None and sw.label in ("EQH", "EQL"):
            self._equal(prev, sw, i)
        if high:
            s.last_high = sw
        else:
            s.last_low = sw
        self._premium_discount(i)

    def _equal(self, prev: Swing, sw: Swing, i: int) -> None:
        high = sw.kind is SwingKind.HIGH
        lo_p, hi_p = min(prev.price, sw.price), max(prev.price, sw.price)
        between = slice(prev.index + 1, sw.index)
        if sw.index - prev.index > 1:
            if high and float(self.h[between].max()) > float(hi_p):
                return
            if not high and float(self.l[between].min()) < float(lo_p):
                return
        fz = float(hi_p) if high else float(lo_p)
        br = (lambda j: bool(self.h[j] > fz)) if high else (lambda j: bool(self.l[j] < fz))
        side = "above" if high else "below"
        z = self._add(
            LiveZone(
                kind=K.EQUAL_HIGHS if high else K.EQUAL_LOWS,
                lo=lo_p,
                hi=hi_p,
                detected=i,
                context=Bias.BULLISH if high else Bias.BEARISH,
                rule_id=f"SMC.{'EQH' if high else 'EQL'}.v1 (2 swings within the equal tolerance)",
                invalidation_rule=f"a later bar trades {side} the zone",
                invalidation_price=hi_p if high else lo_p,
                breaks=br,
            )
        )
        s = self.s
        earlier = s.eq_of.get(prev.index)
        s.eq_of[sw.index] = z
        s.eq_of[prev.index] = z
        if earlier is None or earlier.invalidated is not None or prev.index in s.pooled:
            return
        plo, phi = min(earlier.lo, lo_p), max(earlier.hi, hi_p)
        fp = float(phi) if high else float(plo)
        s.pooled.update((prev.index, sw.index))
        self._add(
            LiveZone(
                kind=K.LIQUIDITY_POOL,
                lo=plo,
                hi=phi,
                detected=i,
                context=Bias.BULLISH if high else Bias.BEARISH,
                rule_id=f"SMC.POOL.v1 (>= 3 equal {'highs' if high else 'lows'})",
                invalidation_rule=f"a later bar trades {side} the pool",
                invalidation_price=phi if high else plo,
                breaks=(lambda j: bool(self.h[j] > fp))
                if high
                else (lambda j: bool(self.l[j] < fp)),
            )
        )

    def _premium_discount(self, i: int) -> None:
        s = self.s
        if s.last_high is None or s.last_low is None or s.last_high.price <= s.last_low.price:
            return
        top, bottom = s.last_high.price, s.last_low.price
        if s.pd_pair is not None:
            if (s.pd_pair[0].hi, s.pd_pair[1].lo) == (top, bottom):
                return  # same dealing range
            for z in s.pd_pair:
                z.expire(i)  # superseded by the new dealing range
        eq = (top + bottom) / Decimal(2)
        ft, fb = float(top), float(bottom)

        def outside(j: int) -> bool:
            return bool(self.c[j] > ft or self.c[j] < fb)

        text = "a later close outside the dealing range, or a new dealing range"
        rid = "SMC.PREMIUM_DISCOUNT.v1 (latest swing high/low, equilibrium = midpoint)"
        prem = self._add(
            LiveZone(K.PREMIUM_ZONE, eq, top, i, Bias.BEARISH, rid, text, top, outside)
        )
        disc = self._add(
            LiveZone(K.DISCOUNT_ZONE, bottom, eq, i, Bias.BULLISH, rid, text, bottom, outside)
        )
        s.pd_pair = (prem, disc)


def _close_below(close: FloatArray, level: float) -> Breaks:
    return lambda j: bool(close[j] < level)


def _close_above(close: FloatArray, level: float) -> Breaks:
    return lambda j: bool(close[j] > level)


def analyse_smc(
    bars: Bars, ind: Indicators, structure: StructureResult, cfg: QuantConfig
) -> SmcResult:
    return _Engine(bars, ind, structure, cfg).run()
