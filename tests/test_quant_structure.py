"""Phase 3 structure, SMC and regime: scenarios, brute-force references,
gaps and the lookahead truncation test."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import numpy as np
import pytest

from btcbot.contracts.analysis import (
    ConfirmationStatus,
    LiquidityKind,
    RegimeLabel,
    StructureEventType,
    StructureZoneKind,
    SwingKind,
)
from btcbot.contracts.common import Bias
from btcbot.quant.analysis import Analysis, analyse
from btcbot.quant.series import Bars
from btcbot.regime.classifier import classify
from tests.quant_helpers import from_closes, from_ohlc, quant_cfg, random_walk, regime_cfg, shift

D = Decimal
K = LiquidityKind
Z = StructureZoneKind


def run(bars: Bars, **cfg: object) -> Analysis:
    return analyse(bars, quant_cfg(**cfg))


@pytest.fixture(scope="module")
def gapped() -> Bars:
    """700 bars from 00:00 UTC (two day boundaries) with a 3-bar gap at 400."""
    a = random_walk(400, seed=21)
    b = shift(random_walk(300, seed=22, start_price=str(a[-1].close)), timedelta(minutes=5 * 403))
    return Bars.from_candles(a + b)


@pytest.fixture(scope="module")
def gapped_analysis(gapped: Bars) -> Analysis:
    return analyse(gapped, quant_cfg())


# -------------------------------------------------------------------- swings


def test_swing_confirmed_only_after_right_bars() -> None:
    rows = [
        (100, 101, 99, 100),
        (100, 102, 99, 101),
        (101, 105, 100, 104),  # pivot high 105
        (104, 104, 101, 102),
        (102, 103, 100, 101),
    ]
    bars = Bars.from_candles(from_ohlc(rows))
    a = run(bars, swing_left=2, swing_right=2)
    before = a.as_of(bars.close_time(3))
    after = a.as_of(bars.close_time(4))
    assert before is not None and after is not None
    assert [s for s in before.swings if s.kind is SwingKind.HIGH] == []
    (sw,) = [s for s in after.swings if s.kind is SwingKind.HIGH]
    assert sw.price == D("105")
    assert sw.pivot_open_time == bars.open_time[2]
    assert sw.confirmed_at == bars.close_time(4)


def test_equal_high_plateau_gives_one_pivot() -> None:
    rows = [
        (100, 101, 99, 100),
        (100, 105, 99, 101),
        (101, 105, 100, 102),  # same high as bar 1: not a new pivot
        (102, 103, 100, 101),
        (101, 102, 99, 100),
    ]
    a = run(Bars.from_candles(from_ohlc(rows)), swing_left=1, swing_right=2)
    highs = [s for s in a.structure.swings if s.kind is SwingKind.HIGH]
    assert [(s.index, s.price) for s in highs] == [(1, D("105"))]


def brute_swings(bars: Bars, left: int, right: int) -> set[tuple[int, int, SwingKind]]:
    h, lo = bars.high.tolist(), bars.low.tolist()
    out = set()
    for seg in bars.segments:
        for p in range(seg.start + left, seg.stop - right):
            if all(h[p] > h[j] for j in range(p - left, p)) and all(
                h[p] >= h[j] for j in range(p + 1, p + right + 1)
            ):
                out.add((p, p + right, SwingKind.HIGH))
            if all(lo[p] < lo[j] for j in range(p - left, p)) and all(
                lo[p] <= lo[j] for j in range(p + 1, p + right + 1)
            ):
                out.add((p, p + right, SwingKind.LOW))
    return out


@pytest.mark.parametrize(("left", "right"), [(1, 1), (3, 3), (2, 5)])
def test_swings_match_brute_force(gapped: Bars, left: int, right: int) -> None:
    a = run(gapped, swing_left=left, swing_right=right)
    got = {(s.index, s.confirmed_index, s.kind) for s in a.structure.swings}
    assert got == brute_swings(gapped, left, right)
    assert all(
        s.price == (gapped.high_d if s.kind is SwingKind.HIGH else gapped.low_d)[s.index]
        for s in a.structure.swings
    )


def test_swing_labels_follow_rule(gapped_analysis: Analysis) -> None:
    a = gapped_analysis
    tol_k = float(quant_cfg().equal_tolerance_atr)
    prev: dict[tuple[int, SwingKind], float] = {}
    for s in a.structure.swings:
        seg = a.bars.segment_of(s.index).start
        before = prev.get((seg, s.kind))
        atr = float(a.indicators.atr[s.confirmed_index])
        if before is None or not np.isfinite(atr):
            assert s.label is None
        else:
            diff = float(s.price) - before
            if abs(diff) <= tol_k * atr:
                assert s.label == ("EQH" if s.kind is SwingKind.HIGH else "EQL")
            elif s.kind is SwingKind.HIGH:
                assert s.label == ("HH" if diff > 0 else "LH")
            else:
                assert s.label == ("HL" if diff > 0 else "LL")
        prev[(seg, s.kind)] = float(s.price)


# ---------------------------------------------------------------- BOS / CHoCH

CLOSES = [100, 101, 103, 102, 101, 104, 105, 103, 100, 98, 99, 97]


def test_bos_and_choch_sequence() -> None:
    bars = Bars.from_candles(from_closes(CLOSES, spread="0.5"))
    a = run(bars, swing_left=1, swing_right=1, atr_period=1)
    ev = [
        (i, e.type, e.direction, e.level, e.invalidation_price)
        for i, e in a.structure.events
        if e.type is not StructureEventType.EXHAUSTION
    ]
    assert ev == [
        (5, StructureEventType.BOS, Bias.BULLISH, D("103.5"), None),  # no swing low yet
        (8, StructureEventType.CHOCH, Bias.BEARISH, D("100.5"), D("105.5")),
        (11, StructureEventType.BOS, Bias.BEARISH, D("97.5"), D("105.5")),
    ]
    assert a.structure.trend[4] is Bias.NEUTRAL
    assert a.structure.trend[5] is Bias.BULLISH
    assert a.structure.trend[8] is Bias.BEARISH
    ms = a.market_structure(bars.close_time(11))
    assert ms is not None and ms.trend_bias is Bias.BEARISH
    for _, e in a.structure.events:
        assert e.detected_at > e.swing_pivot_time


def test_structure_event_invalidation() -> None:
    bars = Bars.from_candles(from_closes([*CLOSES, 104, 106], spread="0.5"))
    a = run(bars, swing_left=1, swing_right=1, atr_period=1)
    choch = next(e for i, e in a.structure.events if i == 8)
    # protected high 105.5: close 106 at bar 13 invalidates the bearish CHoCH
    assert choch.invalidated_at == bars.close_time(13)
    assert choch.as_of(bars.close_time(12)) is not None
    assert choch.as_of(bars.close_time(12)).invalidated_at is None  # type: ignore[union-attr]


def test_exhaustion_follows_rule(gapped_analysis: Analysis) -> None:
    a = gapped_analysis
    d = float(quant_cfg().exhaustion_rsi_divergence)
    rsi = a.indicators.rsi
    by_kind: dict[tuple[int, SwingKind], list[int]] = {}
    expected = set()
    for s in a.structure.swings:
        seg = a.bars.segment_of(s.index).start
        hist = by_kind.setdefault((seg, s.kind), [])
        if hist and s.label in ("HH", "LL"):
            now, before = rsi[s.index], rsi[hist[-1]]
            if np.isfinite(now) and np.isfinite(before):
                if s.label == "HH" and now <= before - d:
                    expected.add((s.confirmed_index, Bias.BEARISH, s.price))
                if s.label == "LL" and now >= before + d:
                    expected.add((s.confirmed_index, Bias.BULLISH, s.price))
        hist.append(s.index)
    got = {
        (i, e.direction, e.level)
        for i, e in a.structure.events
        if e.type is StructureEventType.EXHAUSTION
    }
    assert got == expected and got


# ------------------------------------------------------------ zones and levels


def test_support_resistance_rules(gapped_analysis: Analysis) -> None:
    a = gapped_analysis
    tol_k = float(quant_cfg().sr_tolerance_atr)
    zones = [z for z in a.structure.zones if z.kind in (Z.SUPPORT, Z.RESISTANCE)]
    assert zones
    for z in zones:
        i = a.index_at(z.detected_at)
        assert i is not None
        tol = tol_k * float(a.indicators.atr[i])
        assert z.touches >= 2
        # every clustered swing lies within the tolerance of the confirming swing
        assert float(z.price_high - z.price_low) <= 2 * tol + 1e-9
        assert z.directional_context is (Bias.BEARISH if z.kind is Z.RESISTANCE else Bias.BULLISH)
        if z.invalidated_at is not None and z.invalidated_at != a.bars.close_time(
            a.bars.segment_of(i).stop if a.bars.segment_of(i).stop < len(a.bars) else i
        ):
            j = a.index_at(z.invalidated_at)
            assert j is not None
            c = float(a.bars.close[j])
            inv = float(z.invalidation_price)  # type: ignore[arg-type]
            assert (c > inv) if z.kind is Z.RESISTANCE else (c < inv)


def test_consolidation_breakout_and_breakdown() -> None:
    closes = [100.0 + (0.2 if i % 2 else 0.0) for i in range(20)] + [103.0, 103.5, 100.6, 99.0]
    bars = Bars.from_candles(from_closes(closes, spread="0.1"))
    a = run(bars, atr_period=3, consolidation_bars=8, consolidation_max_range_atr=D("3"))
    boxes = [z for z in a.structure.zones if z.kind is Z.CONSOLIDATION]
    assert boxes
    first = boxes[0]
    assert first.detected_at == bars.close_time(7)  # first full 8-bar window (ATR defined)
    assert first.invalidated_at == bars.close_time(20)  # close 103 leaves the box
    (bo,) = [z for z in a.structure.zones if z.kind is Z.BREAKOUT]
    assert bo.detected_at == bars.close_time(20) and bo.price_low == first.price_high
    assert bo.price_low == D("100.3")  # box top: highest high incl. the 0.1 wick
    assert bo.invalidated_at == bars.close_time(23)  # 100.6 stays above; 99.0 is back below


def test_previous_day_levels(gapped: Bars, gapped_analysis: Analysis) -> None:
    a = gapped_analysis
    pdh = [z for z in a.structure.zones if z.kind is Z.PREVIOUS_DAY_HIGH]
    pdl = [z for z in a.structure.zones if z.kind is Z.PREVIOUS_DAY_LOW]
    # day 1 (bars 0..287) is complete; day 2 is split by the gap -> no level for it
    assert len(pdh) == len(pdl) == 1
    assert pdh[0].price_high == max(gapped.high_d[:288])
    assert pdl[0].price_low == min(gapped.low_d[:288])
    assert pdh[0].detected_at == gapped.open_time[288]  # 00:00 UTC next day
    hi = float(pdh[0].price_high)
    first_above = next((j for j in range(288, len(gapped)) if gapped.high[j] > hi), None)
    if first_above is not None and first_above < 400:
        assert pdh[0].invalidated_at == gapped.close_time(first_above)
    else:
        assert pdh[0].invalidated_at == gapped.close_time(400)  # gap reset


def test_intraday_high_low(gapped: Bars, gapped_analysis: Analysis) -> None:
    ih = gapped_analysis.structure.intraday_high
    assert ih[0] == gapped.high[0] and ih[287] == gapped.high[:288].max()
    assert ih[288] == gapped.high[288]
    # 3 bars missing: index 400 is 01:35 on day 2 and that day lacks its 00:00 bar.
    assert np.isnan(ih[400:573]).all()
    assert gapped.open_time[573].hour == 0 and gapped.open_time[573].minute == 0
    assert ih[573] == gapped.high[573]


# ----------------------------------------------------------------------- SMC


def test_fvg_detection_and_invalidation() -> None:
    rows = [
        (100, 101, 99, 100),
        (100, 101, 99, 100.5),
        (100.5, 101, 100, 100.5),
        (100.5, 108, 100.5, 107),  # displacement candle
        (107, 109, 103, 108),  # low 103 > high[2] 101 -> bullish FVG [101, 103]
        (108, 108.5, 102, 102.5),
        (102.5, 103, 100, 100.5),  # close below 101 -> invalidated
    ]
    bars = Bars.from_candles(from_ohlc(rows))
    a = run(bars, atr_period=1, fvg_min_size_atr=D("0.1"))
    fvg = [z for z in a.smc.levels if z.kind is K.FAIR_VALUE_GAP]
    bull = [z for z in fvg if z.directional_context is Bias.BULLISH]
    assert [(z.price_low, z.price_high, z.detected_at) for z in bull] == [
        (D("101"), D("103"), bars.close_time(4))
    ]
    assert bull[0].invalidated_at == bars.close_time(6)
    assert bull[0].status is ConfirmationStatus.INVALIDATED


def brute_fvg(a: Analysis) -> set[tuple[int, Bias, Decimal, Decimal]]:
    b, m = a.bars, float(quant_cfg().fvg_min_size_atr)
    out = set()
    for seg in b.segments:
        for i in range(seg.start + 2, seg.stop):
            atr = a.indicators.atr[i]
            if not np.isfinite(atr):
                continue
            if b.low[i] > b.high[i - 2] and b.low[i] - b.high[i - 2] >= m * atr:
                out.add((i, Bias.BULLISH, b.high_d[i - 2], b.low_d[i]))
            if b.high[i] < b.low[i - 2] and b.low[i - 2] - b.high[i] >= m * atr:
                out.add((i, Bias.BEARISH, b.high_d[i], b.low_d[i - 2]))
    return out


def test_fvg_matches_brute_force(gapped_analysis: Analysis) -> None:
    a = gapped_analysis
    got = {
        (a.index_at(z.detected_at), z.directional_context, z.price_low, z.price_high)
        for z in a.smc.levels
        if z.kind is K.FAIR_VALUE_GAP
    }
    assert got == brute_fvg(a) and got


def test_displacement_matches_brute_force(gapped_analysis: Analysis) -> None:
    a = gapped_analysis
    b, cfg = a.bars, quant_cfg()
    expected = []
    for seg in b.segments:
        for i in range(seg.start + 1, seg.stop):
            atr, br = a.indicators.atr[i - 1], a.indicators.body_ratio[i]
            if not (np.isfinite(atr) and np.isfinite(br)) or atr <= 0:
                continue
            if (b.high[i] - b.low[i]) >= float(cfg.displacement_range_atr) * atr and br >= float(
                cfg.displacement_min_body_ratio
            ):
                expected.append(i)
    assert list(a.smc.displacement_bars) == expected and expected


def test_buy_side_liquidity_and_sweep() -> None:
    rows = [
        (100, 101, 99, 100),
        (100, 110, 99, 105),  # swing high 110 (L=R=1)
        (105, 106, 102, 103),  # confirms it
        (103, 112, 102, 108),  # trades to 112, closes back below 110: sweep
        (108, 113, 107, 112.5),  # close above 112: sweep invalidated
    ]
    bars = Bars.from_candles(from_ohlc(rows))
    a = run(bars, swing_left=1, swing_right=1, atr_period=1)
    (bsl,) = [z for z in a.smc.levels if z.kind is K.BUY_SIDE_LIQUIDITY]
    assert bsl.price_high == D("110") and bsl.detected_at == bars.close_time(2)
    assert bsl.invalidated_at == bars.close_time(3)
    (sw,) = [z for z in a.smc.levels if z.kind is K.LIQUIDITY_SWEEP]
    assert (sw.price_low, sw.price_high) == (D("110"), D("112"))
    assert sw.directional_context is Bias.BEARISH
    assert sw.detected_at == bars.close_time(3)
    assert sw.invalidated_at == bars.close_time(4)


def test_equal_highs_and_pool() -> None:
    rows = [
        (100, 101, 99, 100),
        (100, 110, 99, 105),  # swing high 110
        (105, 106, 100, 101),
        (101, 110.05, 100, 104),  # swing high 110.05 (equal within tolerance)
        (104, 105, 100, 101),
        (101, 109.98, 100, 103),  # third equal high -> pool
        (103, 104, 100, 101),
        (101, 102, 100, 101),
    ]
    bars = Bars.from_candles(from_ohlc(rows))
    a = run(bars, swing_left=1, swing_right=1, atr_period=1, equal_tolerance_atr=D("0.1"))
    labels = [s.label for s in a.structure.swings if s.kind is SwingKind.HIGH]
    assert labels == [None, "EQH", "EQH"]
    eqh = [z for z in a.smc.levels if z.kind is K.EQUAL_HIGHS]
    assert [(z.price_low, z.price_high) for z in eqh] == [
        (D("110"), D("110.05")),
        (D("109.98"), D("110.05")),
    ]
    (pool,) = [z for z in a.smc.levels if z.kind is K.LIQUIDITY_POOL]
    assert (pool.price_low, pool.price_high) == (D("109.98"), D("110.05"))
    assert pool.detected_at == bars.close_time(6)


def test_order_block_needs_displacement() -> None:
    rows = [
        (100, 101, 99, 100),
        (100, 104, 99.5, 103),  # swing high 104
        (103, 103.5, 101, 101.5),  # bearish candle (order block candidate)
        (101.5, 102, 100.5, 101),  # bearish candle: last before the break
        (101, 109, 101, 108.5),  # bullish displacement, close above 104: BOS
    ]
    bars = Bars.from_candles(from_ohlc(rows))
    a = run(bars, swing_left=1, swing_right=1, atr_period=1)
    (bos,) = [e for _, e in a.structure.events if e.type is StructureEventType.BOS]
    assert bos.direction is Bias.BULLISH and bos.detected_at == bars.close_time(4)
    (ob,) = [z for z in a.smc.levels if z.kind is K.ORDER_BLOCK]
    assert (ob.price_low, ob.price_high) == (D("100.5"), D("102"))
    assert ob.directional_context is Bias.BULLISH
    # Without a displacement there is no order block.
    a2 = run(bars, swing_left=1, swing_right=1, atr_period=1, displacement_range_atr=D("50"))
    assert not [z for z in a2.smc.levels if z.kind is K.ORDER_BLOCK]


def test_premium_discount_midpoint(gapped_analysis: Analysis) -> None:
    a = gapped_analysis
    prem = [z for z in a.smc.levels if z.kind is K.PREMIUM_ZONE]
    disc = [z for z in a.smc.levels if z.kind is K.DISCOUNT_ZONE]
    assert len(prem) == len(disc) > 0
    for p, d in zip(prem, disc, strict=True):
        assert p.price_low == d.price_high == (p.price_high + d.price_low) / 2
        assert p.detected_at == d.detected_at
    t = a.bars.close_time(len(a.bars) - 1)
    snap = a.as_of(t)
    assert snap is not None
    assert len([z for z in snap.active_liquidity if z.kind is K.PREMIUM_ZONE]) <= 1


def test_flat_prices_have_no_structure() -> None:
    bars = Bars.from_candles(from_closes([100] * 80, spread="0"))
    a = run(bars)
    assert a.structure.swings == ()
    assert a.structure.events == ()
    kinds = {z.kind for z in a.smc.levels}
    assert not kinds & {K.FAIR_VALUE_GAP, K.DISPLACEMENT, K.LIQUIDITY_SWEEP, K.ORDER_BLOCK}
    assert set(a.structure.trend) == {Bias.NEUTRAL}


# ------------------------------------------------------------------ gaps


def test_gap_resets_everything(gapped: Bars, gapped_analysis: Analysis) -> None:
    a = gapped_analysis
    reset = gapped.close_time(400)
    every = list(a.structure.zones) + list(a.smc.levels)
    for z in every:
        if z.detected_at < reset:
            assert z.invalidated_at is not None and z.invalidated_at <= reset
    for _, e in a.structure.events:
        if e.detected_at < reset and e.invalidation_price is not None:
            assert e.invalidated_at is not None and e.invalidated_at <= reset
    assert a.structure.trend[400] is Bias.NEUTRAL or any(i == 400 for i, e in a.structure.events)
    # The second segment analysed alone gives the same structures.
    alone = analyse(Bars.from_candles(list(_candles(gapped, 400))), quant_cfg())
    after = [s for s in a.structure.swings if s.index >= 400]
    assert [(s.index - 400, s.kind, s.price, s.label) for s in after] == [
        (s.index, s.kind, s.price, s.label) for s in alone.structure.swings
    ]
    zones_after = [z for z in a.smc.levels if z.detected_at > reset]
    assert [z.model_dump() for z in zones_after] == [
        z.model_dump() for z in alone.smc.levels if z.detected_at > reset
    ]


def _candles(bars: Bars, start: int):  # type: ignore[no-untyped-def]
    from btcbot.contracts import Candle

    for i in range(start, len(bars)):
        yield Candle(
            symbol=bars.symbol,
            timeframe=bars.timeframe,
            open_time=bars.open_time[i],
            open=bars.open_d[i],
            high=bars.high_d[i],
            low=bars.low_d[i],
            close=bars.close_d[i],
            volume=D(str(bars.volume[i])),
            turnover=D(str(bars.turnover[i])),
            confirmed=True,
            source="bybit.archive",
            source_ts=bars.close_time(i),
            ingest_ts=bars.close_time(i),
        )


# ------------------------------------------------------- lookahead truncation


TRUNCATIONS = [
    1,
    2,
    3,
    7,
    15,
    30,
    64,
    120,
    199,
    250,
    287,
    288,
    289,
    333,
    399,
    400,
    401,
    402,
    450,
    520,
    575,
    576,
    577,
    640,
    699,
    700,
]


@pytest.mark.parametrize("k", TRUNCATIONS)
def test_truncation_equals_point_in_time_view(
    gapped: Bars, gapped_analysis: Analysis, k: int
) -> None:
    t = gapped.close_time(k - 1)
    head = analyse(gapped.head(k), quant_cfg())
    assert head.as_of(t) == gapped_analysis.as_of(t)
    assert head.market_structure(t) == gapped_analysis.market_structure(t)
    rc = regime_cfg()
    assert classify(head, k - 1, rc) == classify(gapped_analysis, k - 1, rc)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_truncation_dense_on_other_walks(seed: int) -> None:
    bars = Bars.from_candles(random_walk(260, seed=seed))
    full = analyse(bars, quant_cfg())
    for k in range(1, 261, 7):
        t = bars.close_time(k - 1)
        assert analyse(bars.head(k), quant_cfg()).as_of(t) == full.as_of(t), k


def test_deterministic(gapped: Bars, gapped_analysis: Analysis) -> None:
    again = analyse(gapped, quant_cfg())
    t = gapped.close_time(len(gapped) - 1)
    assert again.as_of(t) == gapped_analysis.as_of(t)


def test_as_of_before_first_close_is_none(gapped_analysis: Analysis) -> None:
    assert gapped_analysis.as_of(gapped_analysis.bars.open_time[0]) is None


# --------------------------------------------------------------------- regime


def test_regime_warm_up_gives_no_regime(gapped_analysis: Analysis) -> None:
    res = classify(gapped_analysis, 30, regime_cfg())
    assert res.regime is None and "warm-up" in res.reasons[0]
    after_gap = classify(gapped_analysis, 410, regime_cfg())
    assert after_gap.regime is None  # warm-up restarts after the gap


def _trend(step: float, n: int = 260) -> Bars:
    closes = []
    price = 1000.0
    for i in range(n):  # staircase with pullbacks so swings and breaks form
        price += step if i % 10 < 6 else -step * 0.6  # 6 bars with, 4 against
        closes.append(round(price, 1))
    return Bars.from_candles(from_closes(closes, spread="0.5"))


def test_regime_bull_and_bear() -> None:
    for step, label in ((3.0, RegimeLabel.BULL_TREND), (-3.0, RegimeLabel.BEAR_TREND)):
        bars = _trend(step)
        a = analyse(bars, quant_cfg())
        res = classify(a, len(bars) - 1, regime_cfg())
        assert res.regime is not None
        assert res.regime.primary is label, res.regime.reasons
        assert res.regime.features["trend_bias"] == (1.0 if step > 0 else -1.0)


def test_regime_flat_is_range_without_volatility_labels() -> None:
    bars = Bars.from_candles(from_closes([100] * 260, spread="0.5"))
    res = classify(analyse(bars, quant_cfg()), 259, regime_cfg())
    assert res.regime is not None
    assert res.regime.primary is RegimeLabel.RANGE
    assert res.regime.secondary == ()  # mid-rank percentile of equal values is 50
    assert res.regime.features["atr_pct_percentile"] == 50.0


def test_regime_high_volatility_and_expansion() -> None:
    closes = [100.0 + (0.3 if i % 2 else 0.0) for i in range(250)]
    closes += [100.0 + 4.0 * (i % 2) for i in range(12)]
    bars = Bars.from_candles(from_closes(closes, spread="0.1"))
    res = classify(analyse(bars, quant_cfg()), len(bars) - 1, regime_cfg())
    assert res.regime is not None
    assert RegimeLabel.HIGH_VOLATILITY in res.regime.secondary
    assert RegimeLabel.VOLATILITY_EXPANSION in res.regime.secondary


def test_regime_warm_up_length_is_documented_value() -> None:
    bars = Bars.from_candles(random_walk(200, seed=5))
    a = analyse(bars, quant_cfg())
    first = next(i for i in range(len(bars)) if classify(a, i, regime_cfg()).regime)
    q, r = quant_cfg(), regime_cfg()
    expected = max(q.ema_slow - 1, q.momentum_period, q.atr_period - 1 + r.volatility_lookback - 1)
    assert first == expected == 112  # 113 bars (OPERATIONS.md, KNOWN_LIMITATIONS.md)
