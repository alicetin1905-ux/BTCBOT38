"""Phase 8: pullback math, the strategy interface and strategies A-F."""

from __future__ import annotations

import ast
import hashlib
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

import btcbot.strategies
from btcbot.backtest.signals import slots
from btcbot.contracts.analysis import ConfirmationStatus as Status
from btcbot.contracts.analysis import LiquidityKind, MicrostructureState, RegimeLabel
from btcbot.contracts.analysis import StructureZoneKind as K
from btcbot.contracts.common import Bias, Direction, SignalAction, Timeframe
from btcbot.contracts.events import EventRestriction
from btcbot.contracts.trading import StrategySignal
from btcbot.data.resample import resample
from btcbot.quant.analysis import analyse
from btcbot.quant.pullback import accepted_range, depth_pct, measure
from btcbot.quant.series import Bars
from btcbot.strategies.atlas import Atlas
from btcbot.strategies.base import Module, Strategy
from btcbot.strategies.breakout import Breakout
from btcbot.strategies.catalog import STRATEGIES
from btcbot.strategies.chandelier import Chandelier, chandelier, zlsma
from btcbot.strategies.context import History, StrategyContext
from btcbot.strategies.drift import Drift, drifting
from btcbot.strategies.follow import Follow, last_move
from btcbot.strategies.momentum import MomentumContinuation
from btcbot.strategies.superflip import SuperFlip, supertrend
from btcbot.strategies.sweep import SweepReversal
from btcbot.strategies.trend import TrendFollowing
from tests.committee_helpers import signal
from tests.event_helpers import assess as event_assess
from tests.quant_helpers import START
from tests.strategy_helpers import (
    STUDY,
    SYM,
    Bar,
    atlas_long,
    breakout_long,
    btc_view,
    candles,
    cfg,
    chandelier_long,
    context,
    drift_long,
    flow,
    follow_long,
    history,
    leader,
    mirror,
    momentum_long,
    moves,
    superflip_long,
    sweep_long,
    trend_long,
    wave,
)

L, S = Direction.LONG, Direction.SHORT
M5, M15, M30, H1 = Timeframe.M5, Timeframe.M15, Timeframe.M30, Timeframe.H1
H4 = Timeframe.H4
CASES: dict[str, tuple[type[Strategy], Any, str]] = {
    "breakout": (Breakout, breakout_long, "RANGE"),
    "trend": (TrendFollowing, trend_long, "BULL_TREND"),
    "sweep": (SweepReversal, sweep_long, "RANGE"),
    "momentum": (MomentumContinuation, momentum_long, "BULL_TREND"),
    "drift": (Drift, drift_long, "BULL_TREND"),
    "superflip": (SuperFlip, superflip_long, "BULL_TREND"),
    "chandelier": (Chandelier, chandelier_long, "BULL_TREND"),
    "follow": (Follow, follow_long, "BULL_TREND"),
    "atlas": (Atlas, atlas_long, "BULL_TREND"),
}
each = pytest.mark.parametrize("name", CASES)


def run(
    name: str, bars: list[Bar] | None = None, without: Any = STUDY, **kw: Any
) -> StrategySignal:
    cls, make, regime = CASES[name]
    ctx = context(bars or make(), kw.pop("regime", regime), *kw.pop("labels", ()), **kw)
    return cls(cfg(), without).evaluate(ctx)


def why(s: StrategySignal, d: str = "LONG") -> str:
    assert s.action is SignalAction.NO_TRADE, s.evidence
    return next(e for e in s.evidence if e.startswith(d) or ":" not in e)


# -------------------------------------------------------------- pullback math
def test_pullback_follows_the_definition_of_the_specification() -> None:
    assert depth_pct(L, 1000, 997) == pytest.approx(0.3)
    assert depth_pct(S, 1000, 1003) == pytest.approx(0.3)
    high, low, close = (np.array(x, dtype=float) for x in ([101, 110, 108], [95, 100, 106], [100, 109, 107]))  # fmt: skip  # noqa: E501
    p = measure(L, high, low, close)
    assert p is not None
    assert (p.extreme, p.turning_price) == (110, 106)  # not the 100 of the bar of the high itself
    assert p.depth_pct == pytest.approx(3 / 110 * 100)
    assert p.deepest_pct == pytest.approx(4 / 110 * 100)
    q = measure(S, 200 - low, 200 - high, 200 - close)
    assert q is not None
    assert (q.extreme, q.turning_price) == (90, 94)


def test_no_pullback_while_the_last_bar_makes_the_extreme() -> None:
    x = np.array([1.0, 2.0, 3.0])
    assert measure(L, x + 1, x, x) is None
    assert measure(L, x[:0], x[:0], x[:0]) is None


@pytest.mark.parametrize(
    ("atr", "expected"),
    [
        (0.001, (0.15, 0.30)),  # quiet: at most 3 ATR deep
        (0.002, (0.15, 0.60)),
        (0.008, (0.40, 0.60)),  # wild: at least half an ATR
        (0.0004, (0.15, 0.12)),  # too quiet for a pullback of this size: empty range
        (0.02, (1.0, 0.60)),  # too wild: empty
    ],
)
def test_volatility_only_narrows_the_range(atr: float, expected: tuple[float, float]) -> None:
    assert accepted_range(cfg().pullback, atr) == pytest.approx(expected)
    fixed = cfg(pullback={"volatility_aware": False}).pullback
    assert accepted_range(fixed, atr) == pytest.approx((0.15, 0.60))


# --------------------------------------------------------------- the strategies
@each
def test_finds_its_setup(name: str) -> None:
    s = run(name)
    assert s.action is SignalAction.LONG, s.evidence
    assert s.entry_price is not None
    assert s.stop_loss is not None
    assert s.risk is not None
    r = s.entry_price - s.stop_loss
    assert s.risk.stop_distance == r > 0
    assert [tp - s.entry_price for tp in s.take_profits] == [
        r * m for m in (Decimal("1.5"), Decimal("2.5"), Decimal("3.5")) if not CASES[name][0].trails
    ]
    assert len(s.risk.reward_to_risk) == len(s.take_profits)
    assert s.setup_id
    assert s.invalidation
    assert s.strategy_id == name
    assert s.without == ("EVENT_RISK", "MICROSTRUCTURE")
    assert s.risk.round_trip_cost_r == pytest.approx(0.0015 * float(s.entry_price / r))


@each
def test_a_live_scan_runs_after_the_close_and_says_the_same(name: str) -> None:
    """A replay judges exactly at the close, the live scan some seconds later."""
    cls, make, label = CASES[name]
    ctx = context(make(), label)
    seconds = [replace(ctx, as_of=ctx.as_of + timedelta(seconds=n)) for n in (1, 20, 299)]
    exact = run(name)
    for late in seconds:
        s = cls(cfg(), STUDY).evaluate(late)
        assert (s.action, s.setup_id, s.entry_price, s.stop_loss, s.evidence) == (
            exact.action, exact.setup_id, exact.entry_price, exact.stop_loss, exact.evidence,
        )  # fmt: skip


def test_that_holds_for_the_breakout_without_pullback_too() -> None:
    ctx = context(breakout_long()[:-5])
    s = Breakout(cfg(), STUDY | {Module.PULLBACK})
    assert s.evaluate(ctx).action is SignalAction.LONG
    assert s.evaluate(replace(ctx, as_of=ctx.as_of + timedelta(seconds=40))).action is (
        SignalAction.LONG
    )


@each
def test_short_is_the_mirror_image(name: str) -> None:
    _, make, regime = CASES[name]
    up = run(name)
    down = run(name, mirror(make()), regime=regime.replace("BULL", "BEAR"))
    assert down.action is SignalAction.SHORT, down.evidence
    assert up.entry_price is not None
    assert up.stop_loss is not None
    assert down.entry_price == 2000 - up.entry_price
    assert down.stop_loss == 2000 - up.stop_loss


@each
def test_one_bar_earlier_there_is_no_signal(name: str) -> None:
    """The last bar is the confirmation: without it nothing may happen."""
    assert run(name, CASES[name][1]()[:-1]).action is SignalAction.NO_TRADE


@each
def test_needs_a_convincing_5m_confirmation(name: str) -> None:
    bars = CASES[name][1]()
    o, h, lo, c, v = bars[-1]
    doji = [*bars[:-1], (o, h + 1, lo - 0.05, o + (c - o) * 0.3, v)]
    assert run(name, doji).action is SignalAction.NO_TRADE
    inside = replace(context(bars, CASES[name][2]))
    f = inside.frames[M5]
    strategy = CASES[name][0](cfg(), STUDY)
    assert strategy.confirmed(f, L) is None
    assert strategy.confirmed(f, S) is not None
    assert strategy.confirmed(f, L, strict=True) is None  # volume of the last bar is high


@each
@pytest.mark.parametrize(
    ("regime", "labels", "allowed"),
    [
        (
            "BULL_TREND",
            (),
            set(CASES),
        ),
        ("RANGE", (), {"breakout", "sweep", "drift", "superflip", "chandelier", "follow", "atlas"}),
        ("BEAR_TREND", (), set()),
        ("BEAR_TREND", ("TREND_EXHAUSTION",), {"sweep"}),
        (
            "BULL_TREND",
            ("TREND_EXHAUSTION",),
            {"sweep", "drift", "superflip", "chandelier", "follow", "atlas"},
        ),
        (
            "BULL_TREND",
            ("VOLATILITY_EXPANSION",),
            {
                "breakout",
                "trend",
                "momentum",
                "drift",
                "superflip",
                "chandelier",
                "follow",
                "atlas",
            },
        ),
        ("BULL_TREND", ("EVENT_DRIVEN",), set()),
        (
            "RANGE",
            ("LOW_VOLATILITY",),
            {"breakout", "sweep", "drift", "superflip", "chandelier", "follow", "atlas"},
        ),
    ],
)
def test_only_in_permitted_regimes(
    name: str, regime: str, labels: tuple[str, ...], allowed: set[str]
) -> None:
    s = run(name, regime=regime, labels=labels)
    if name in allowed:
        assert s.action is SignalAction.LONG, s.evidence
    else:
        assert "not permitted" in why(s)


def test_every_regime_is_decided_for_every_strategy() -> None:
    for cls in STRATEGIES:
        p = cls.permitted
        assert p.long | p.short
        assert RegimeLabel.EVENT_DRIVEN in p.blocked
        assert cls.hypothesis
        assert cls.core <= cls.uses


# ------------------------------------------------------- A: breakout in detail
def changed(at: int, *new: Bar) -> list[Bar]:
    b = breakout_long()
    return b[:at] + list(new)


def test_breakout_needs_volume_unless_it_is_switched_off() -> None:
    quiet = [(*b[:4], 10) if b[4] == 60 else b for b in breakout_long()]
    assert "breakout volume" in why(run("breakout", quiet))
    assert run("breakout", quiet, STUDY | {Module.VOLUME}).action is SignalAction.LONG


def test_breakout_is_over_when_price_closes_back_through_the_level() -> None:
    deep = changed(-1, (1015.1, 1015.2, 1009.9, 1010.2, 20), (1010.2, 1016.2, 1010.1, 1016, 30))
    assert "closed back through the level" in why(run("breakout", deep))


def test_breakout_rejects_a_pullback_that_is_too_deep_or_too_small() -> None:
    deep = changed(-1, (1015.1, 1015.2, 1013.2, 1013.5, 20), (1013.5, 1016.2, 1013.4, 1016, 30))
    assert "deeper" in why(run("breakout", deep))
    small = changed(-1, (1015.1, 1019.2, 1015.05, 1019, 30))
    assert "smaller" in why(run("breakout", small))


def test_breakout_never_chases_a_new_extreme() -> None:
    chase = changed(-1, (1015.1, 1021, 1015, 1020.8, 60))
    assert "waiting for a pullback" in why(run("breakout", chase))


def test_breakout_expires() -> None:
    late = CASES["breakout"][0](cfg(strategies__breakout={"max_age_minutes": 15}), STUDY)
    assert "no close beyond" in why(late.evaluate(context(breakout_long())))


def test_breakout_without_pullback_enters_only_at_the_breakout_itself() -> None:
    off = STUDY | {Module.PULLBACK}
    at_break = breakout_long()[:-5]
    assert run("breakout", at_break, off).action is SignalAction.LONG
    assert "waiting" in why(run("breakout", at_break))
    assert "missed" in why(run("breakout", breakout_long(), off))


def test_an_intraday_extreme_must_have_stood_for_a_while() -> None:
    bars = breakout_long(first_day=False)
    s = run("breakout", bars)
    assert s.action is SignalAction.LONG, s.evidence
    assert "intraday high 1010.5" in s.evidence[0]
    strict = Breakout(cfg(strategies__breakout={"min_level_age_minutes": 600}), STUDY)
    assert "no close beyond" in why(strict.evaluate(context(bars)))


def test_costs_room_and_stop_limits_refuse_a_setup() -> None:
    ctx = context(breakout_long())

    def with_common(**over: Any) -> str:
        return why(Breakout(cfg(strategies__common=over), STUDY).evaluate(ctx))

    assert "costs of" in with_common(max_cost_r=Decimal("0.2"))
    assert "outside" in with_common(max_stop_atr=Decimal("0.6"))
    assert "outside" in with_common(min_stop_atr=Decimal("3.9"))


def test_room_is_the_distance_to_the_nearest_valid_level_ahead() -> None:
    strategy = Breakout(cfg(), STUDY)
    z = next(z for z in context(sweep_long()).frames[M30].zones(K.RESISTANCE, K.SUPPORT))

    def ctx(d: Direction, *levels: tuple[str, bool]) -> Any:
        """Zones of 1 point wide on the 30M frame; the 1H frame has none."""
        made = [
            z.model_copy(
                update={
                    "price_low": Decimal(p),
                    "price_high": Decimal(p) + 1,
                    "status": Status.CONFIRMED if ok else Status.INVALIDATED,
                }
            )
            for p, ok in levels
        ]
        seen: list[Any] = []

        def zones(*kinds: Any) -> list[Any]:
            seen.append(kinds)
            assert set(kinds) == (
                {K.RESISTANCE, K.PREVIOUS_DAY_HIGH} if d is L else {K.SUPPORT, K.PREVIOUS_DAY_LOW}
            )
            return made

        return SimpleNamespace(
            frames={M30: SimpleNamespace(zones=zones), H1: SimpleNamespace(zones=lambda *k: [])}
        )

    levels = (("90", True), ("104", False), ("110", True), ("130", True))
    assert strategy._room(ctx(L, *levels), L, 100, 5) == 2  # behind and invalid do not count
    assert strategy._room(ctx(S, *levels), S, 100, 5) == pytest.approx(9 / 5)
    assert strategy._room(ctx(L, ("90", True)), L, 100, 5) is None


def test_too_little_room_refuses_the_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    for room, action in ((1.49, SignalAction.NO_TRADE), (1.5, SignalAction.LONG)):
        monkeypatch.setattr(Strategy, "_room", lambda *_, room=room: room)
        s = run("breakout")
        assert s.action is action
    assert s.risk is not None
    assert s.risk.room_r == 1.5


def test_the_stop_goes_behind_a_valid_order_block_around_it() -> None:
    ctx = context(breakout_long())
    strategy = Breakout(cfg(), STUDY)
    setup = strategy.find(ctx, L)
    assert not isinstance(setup, str)

    def block(low: str, high: str, valid: bool = True, bias: Bias = Bias.BULLISH) -> Any:
        return SimpleNamespace(
            is_valid=valid,
            directional_context=bias,
            price_low=Decimal(low),
            price_high=Decimal(high),
        )

    def stop(*blocks: Any, off: Any = STUDY) -> float:
        frame: Any = SimpleNamespace(levels=lambda *_: list(blocks))
        framed = replace(setup, frame=frame)
        return Breakout(cfg(), off)._behind_order_block(framed, L)[0]

    assert setup.anchor == 1010.5
    assert stop(block("1008", "1011")) == 1008
    assert stop(block("1008", "1011"), block("1007", "1012")) == 1007
    assert stop(block("1008", "1010")) == 1010.5  # not around the anchor
    assert stop(block("1008", "1011", valid=False)) == 1010.5
    assert stop(block("1008", "1011", bias=Bias.BEARISH)) == 1010.5
    assert stop(block("1008", "1011"), off=STUDY | {Module.SMC}) == 1010.5


# ----------------------------------------------------------- C: sweep in detail
def test_sweep_needs_equal_lows_not_any_low() -> None:
    bars = sweep_long()
    # The first of the two lows is a point lower: the later low is not equal to it.
    one = [
        (o, h, lo - 3, c, v) if 146 <= i <= 152 else (o, h, lo, c, v)
        for i, (o, h, lo, c, v) in enumerate(bars)
    ]
    assert run("sweep", one).action is SignalAction.NO_TRADE


def test_sweep_needs_rejection_displacement_and_a_break_of_structure() -> None:
    bars = sweep_long()
    strict = SweepReversal(cfg(strategies__sweep={"min_rejection": Decimal(1)}), STUDY)
    assert "no rejection" in why(strict.evaluate(context(bars)))
    assert "missed" in why(
        SweepReversal(cfg(strategies__sweep={"max_extension_atr": Decimal(1)}), STUDY).evaluate(
            context(bars)
        )
    )
    old = SweepReversal(cfg(strategies__sweep={"max_age_minutes": 10}), STUDY)
    assert "no valid liquidity sweep" in why(old.evaluate(context(bars)))


def test_a_strategy_cannot_run_without_its_core() -> None:
    with pytest.raises(ValueError, match="cannot work without"):
        SweepReversal(cfg(), {Module.SMC})


# --------------------------------------------------------------- shared inputs
@each
def test_btc_influence_can_refuse_and_ask_for_more(name: str) -> None:
    against = {
        "stance": "OPPOSING",
        "score": 10,
        "reject_recommended": True,
        "requires_additional_confirmation": True,
    }
    assert "BTC opposes" in why(run(name, btc=against))
    unknown = {"stance": "UNAVAILABLE", "score": None, "requires_additional_confirmation": True}
    assert "BTC influence unavailable" in why(run(name, btc=unknown))
    doubt = {"stance": "OPPOSING", "score": 35, "requires_additional_confirmation": True}
    assert run(name, btc=doubt).action is SignalAction.LONG  # the last bar has high volume
    bars = CASES[name][1]()
    calm: list[Any] = [*bars[:-1], (*bars[-1][:4], 1)]
    if name != "momentum":  # its own volume rule would refuse first
        assert "additional confirmation" in why(run(name, calm, btc=doubt))
    assert run(name, btc=against, without=STUDY | {Module.BTC_INFLUENCE}).action is not (
        SignalAction.NO_TRADE
    )


@each
def test_a_live_signal_needs_events_and_order_flow(name: str) -> None:
    """Without switched-off checks: missing inputs mean NO TRADE, complete ones may pass."""
    bars = CASES[name][1]()
    t, mid = START + len(bars) * timedelta(minutes=5), bars[-1][3]
    calm = event_assess([], t, SYM)
    assert calm.entries_allowed
    assert "event risk not assessed" in run(name, without=()).evidence
    assert "no live order book" in why(run(name, without=(), events=calm))

    good = run(name, without=(), events=calm, microstructure=flow(t, mid))
    assert good.action is SignalAction.LONG, good.evidence
    assert good.without == ()
    assert any("order flow" in e for e in good.evidence)

    blocked = calm.model_copy(update={"restriction": EventRestriction.BLOCK_NEW_ENTRIES})
    s = run(name, without=(), events=blocked, microstructure=flow(t, mid))
    assert s.evidence == ("event risk: BLOCK_NEW_ENTRIES",)
    against = run(name, without=(), events=calm, microstructure=flow(t, mid, -0.6))
    assert against.action is SignalAction.NO_TRADE
    shaky = flow(t, mid, state=MicrostructureState.LIQUIDITY_UNSTABLE, reject_recommended=True)
    assert "microstructure rejects" in why(run(name, without=(), events=calm, microstructure=shaky))


@each
def test_flow_without_a_full_window_or_execution_is_no_support(name: str) -> None:
    bars = CASES[name][1]()
    t, mid = START + len(bars) * timedelta(minutes=5), bars[-1][3]
    only = frozenset({Module.EVENT_RISK})
    assert (
        run(name, without=only, microstructure=flow(t, mid, cvd=None)).action
        is SignalAction.NO_TRADE
    )
    if name in ("trend", "sweep", "drift", "superflip", "chandelier", "follow", "atlas"):
        bad = flow(t, mid)
        poor = bad.model_copy(
            update={
                "execution": tuple(q.model_copy(update={"adequate": False}) for q in bad.execution)
            }
        )
        assert "execution quality" in why(run(name, without=only, microstructure=poor))


@each
def test_a_worse_measured_cost_replaces_the_assumption(name: str) -> None:
    bars = CASES[name][1]()
    t, mid = START + len(bars) * timedelta(minutes=5), bars[-1][3]
    m = flow(t, mid)
    dear = m.model_copy(
        update={
            "execution": tuple(q.model_copy(update={"total_cost_bps": 6.0}) for q in m.execution)
        }
    )
    strategy = CASES[name][0](cfg(), {Module.EVENT_RISK})
    assert strategy._round_trip_bps(context(bars, microstructure=m), L) == pytest.approx(15)
    assert strategy._round_trip_bps(context(bars, microstructure=dear), L) == pytest.approx(23)


@each
def test_missing_or_stale_data_means_no_trade(name: str) -> None:
    cls, make, _ = CASES[name]
    bars = make()
    h, t = history(bars), START + len(bars) * timedelta(minutes=5)
    late = h.at(SYM, t + timedelta(minutes=5), lambda d: btc_view(d, t))
    s = cls(cfg(), STUDY).evaluate(late)
    assert s.action is SignalAction.NO_TRADE
    assert any("stale" in e for e in s.evidence)
    ctx = replace(context(bars), regime=None, regime_reasons=("warm-up",))
    assert cls(cfg(), STUDY).evaluate(ctx).evidence == ("no regime: warm-up",)


# ------------------------------------------------- same data, no future, no writes
@each
def test_the_future_changes_nothing(name: str) -> None:
    """The same moment seen from a longer history gives the same signal and the same id."""
    cls, make, regime = CASES[name]
    bars = make()
    t = START + len(bars) * timedelta(minutes=5)
    p = bars[-1][3]
    after = [(p, p + 30, p - 30, p + 25, 500)] * 60
    longer = history([*bars, *after]).at(SYM, t, lambda d: btc_view(d, t))
    a = context(bars, regime)
    b = replace(longer, regime=a.regime, missing=(), leader=a.leader)  # it has its own test
    assert cls(cfg(), STUDY).evaluate(b) == cls(cfg(), STUDY).evaluate(a)
    assert a.snapshot_id == b.snapshot_id
    for tf, f in a.frames.items():
        g = b.frames[tf]
        assert (len(f), f.closed_at, f.trend) == (len(g), g.closed_at, g.trend)
        assert np.array_equal(f.close, g.close)
        assert np.array_equal(f.ind("ema_fast"), g.ind("ema_fast"), equal_nan=True)
        assert f.zones(*K) == g.zones(*K)
        assert f.levels(*LiquidityKind) == g.levels(*LiquidityKind)
        assert f.events(START) == g.events(START)


def test_a_frame_cannot_be_written_or_read_beyond_its_end() -> None:
    bars = breakout_long()
    f = history(bars).at(SYM, START + timedelta(days=1), lambda d: None).frames[M5]
    assert len(f) == 288
    assert f.closed_at == START + timedelta(days=1)
    with pytest.raises(ValueError, match="read-only"):
        f.close[0] = 1
    with pytest.raises(ValueError, match="read-only"):
        f.ind("atr")[0] = 1
    with pytest.raises(IndexError):
        f.opened(288)
    assert f.since(START + timedelta(days=5)) == 288
    assert f.since(START) == 0


def test_the_snapshot_id_covers_every_input() -> None:
    bars = breakout_long()
    t = START + len(bars) * timedelta(minutes=5)
    none = lambda d: None  # noqa: E731
    base = history(bars).at(SYM, t, none).snapshot_id
    assert history(bars).at(SYM, t, none).snapshot_id == base
    other = [(bars[0][0], bars[0][1] + 0.1, *bars[0][2:]), *bars[1:]]
    assert history(other).at(SYM, t, none).snapshot_id != base
    c5 = candles(bars[:2])
    louder = [c5[0].model_copy(update={"volume": Decimal(11)}), c5[1]]
    one, two = (
        History({(SYM, M5): analyse(Bars.from_candles(x), cfg().quant)}, cfg()).digest(t)
        for x in (c5, louder)
    )
    assert one != two
    assert history(bars).at(SYM, t, none, microstructure=flow(t, 1016)).snapshot_id != base
    with pytest.raises(ValueError, match="microstructure is not from"):
        history(bars).at(SYM, t, none, microstructure=flow(t - timedelta(seconds=1), 1016))


def test_nothing_reaches_over_a_data_gap() -> None:
    c5 = candles(breakout_long())
    del c5[380]
    h = History({(SYM, M5): analyse(Bars.from_candles(c5), cfg().quant)}, cfg())
    f = h.at(SYM, c5[-1].close_time, lambda d: None).frames[M5]
    assert len(f) == len(f.close) == len(f.ind("atr")) == len(c5) - 380


def test_identical_input_for_all_and_no_side_effects() -> None:
    ctx = context(breakout_long())
    first = [cls(cfg(), STUDY).evaluate(ctx) for cls in STRATEGIES]
    again = [cls(cfg(), STUDY).evaluate(ctx) for cls in reversed(STRATEGIES)]
    assert first == list(reversed(again))
    assert {s.snapshot_id for s in first} == {ctx.snapshot_id}
    assert {s.as_of for s in first} == {ctx.as_of}


# ------------------------------------------------------------------- identity
def test_parameter_hash_changes_with_anything_that_can_change_a_signal() -> None:
    base = {cls.id: cls(cfg()).parameter_hash() for cls in STRATEGIES}
    assert len(set(base.values())) == len(STRATEGIES) == 9
    assert {cls.id: cls(cfg()).parameter_hash() for cls in STRATEGIES} == base
    shared = cfg(strategies__common={"max_cost_r": Decimal("0.31")})
    assert all(cls(shared).parameter_hash() != base[cls.id] for cls in STRATEGIES)
    own = cfg(strategies__sweep={"max_age_minutes": 361})
    changed_ids = {cls.id for cls in STRATEGIES if cls(own).parameter_hash() != base[cls.id]}
    assert changed_ids == {"sweep"}


#: Entry, stop and evidence of the situations, per version. If a rule changes, this
#: test fails: raise the version of the strategy, then record the new values.
GOLDEN = {
    ("breakout", "1.0.0"): "1016 1009.57512964 b3a962b06dc1",
    ("trend", "1.0.0"): "1097.2 1090.99371338 9d5d1fc5a11c",
    ("sweep", "1.0.0"): "995.6 984.06440294 d7399ca1a1de",
    ("momentum", "1.0.0"): "1016.6 1008.88542664 dd5717af285c",
    ("drift", "1.0.0"): "1007.5 974.31060405 32147e200551",
    ("superflip", "1.0.0"): "1057.5 1040.97316089 9601b6fac45a",
    ("follow", "1.0.0"): "1003.0 993.73653472 cbc7cc325b7b",
    ("atlas", "1.0.0"): "1001.5 989.95950317 a5c9ecef094f",
    ("chandelier", "1.0.0"): "963.5 921.42311129 b384105800f0",
}


@each
def test_a_rule_change_needs_a_new_version(name: str) -> None:
    s = run(name)
    key = (s.strategy_id, s.strategy_version)
    assert key in GOLDEN, "new version: record its values here"
    said = hashlib.sha256("|".join(s.evidence).encode()).hexdigest()[:12]
    assert GOLDEN[key] == f"{s.entry_price} {s.stop_loss} {said}"


# --------------------------------------------- every single condition is needed
class Shadow:
    """A frame in which some answers are replaced."""

    def __init__(self, f: Any, ind: dict[str, Any] | None = None, **over: Any) -> None:
        self._f, self._ind, self._over = f, ind or {}, over

    def __getattr__(self, name: str) -> Any:
        return self._over[name] if name in self._over else getattr(self._f, name)

    def __len__(self) -> int:
        return len(self._f)

    def ind(self, name: str) -> Any:
        x = self._f.ind(name)
        return self._ind[name](x) if name in self._ind else x


def refusal(name: str, tf: Timeframe, **over: Any) -> str:
    """Why the valid situation is refused once one thing is different."""
    cls, make, primary = CASES[name]
    ctx = context(make(), primary)
    frames: Any = {**ctx.frames, tf: Shadow(ctx.frames[tf], **over)}
    return why(cls(cfg(), STUDY).evaluate(replace(ctx, frames=frames)))


def flipped(x: Any) -> Any:
    return -x


@pytest.mark.parametrize(
    ("name", "tf", "ind", "reason"),
    [
        ("breakout", M15, {"momentum": flipped}, "momentum is deteriorating"),
        ("breakout", M15, {"macd_hist": flipped}, "momentum is deteriorating"),
        ("breakout", M15, {"atr": lambda x: x * 9}, "without displacement"),
        ("breakout", M5, {"atr_pct": lambda x: x * 50}, "volatility leaves no valid"),
        ("trend", H1, {"ema_fast": lambda x: x - 99}, "1H moving averages are not aligned"),
        ("trend", M30, {"ema_slow": lambda x: x + 99}, "30M moving averages are not aligned"),
        ("trend", H1, {"ema_slow": lambda x: x * np.nan}, "undefined"),
        ("trend", H1, {"ema_trend": lambda x: x + 999}, "long moving average"),
        ("trend", H1, {"rsi": lambda x: x + 40}, "RSI"),
        ("trend", H1, {"rsi": lambda x: x - 40}, "RSI"),
        ("trend", M30, {"ema_fast": lambda x: x - 5}, "no return to the 30M average"),
        ("trend", M30, {"ema_fast": lambda x: x + 9}, "not back beyond the average"),
        ("trend", M15, {"macd_hist": flipped}, "momentum does not turn"),
        ("momentum", H1, {"ema_fast": lambda x: x - 99}, "1H trend is not aligned"),
        ("momentum", M15, {"bb_bandwidth": flipped}, "volatility does not expand"),
        ("momentum", M15, {"relative_volume": lambda x: x * 0.1}, "volume"),
        ("momentum", M15, {"atr": lambda x: x * 9}, "no momentum in the bar"),
        ("momentum", M15, {"atr": lambda x: x * 0.5}, "too far"),
    ],
)
def test_each_indicator_condition_is_needed(
    name: str, tf: Timeframe, ind: dict[str, Any], reason: str
) -> None:
    assert reason in refusal(name, tf, ind=ind)


@pytest.mark.parametrize(
    ("name", "tf", "reason"),
    [
        ("trend", H1, "1H structure is"),
        ("trend", M30, "30M structure is"),
        ("momentum", H1, "1H trend is not"),
    ],
)
def test_opposite_structure_is_refused(name: str, tf: Timeframe, reason: str) -> None:
    assert reason in refusal(name, tf, trend=Bias.BEARISH)


def test_the_sweep_needs_all_of_its_parts_in_this_order() -> None:
    ctx = context(sweep_long())
    f, m = ctx.frames[M30], ctx.frames[M15]
    kind = LiquidityKind
    sweep = f.levels(kind.LIQUIDITY_SWEEP)[0]
    at = sweep.detected_at

    def levels(frame: Any, change: Any) -> Any:
        return lambda *k: change(frame.levels(*k), k)

    # Lows that an earlier bar had already taken.
    early = {"invalidated_at": at - timedelta(minutes=30)}
    taken = levels(
        f,
        lambda zs, k: zs if kind.LIQUIDITY_SWEEP in k else [z.model_copy(update=early) for z in zs],
    )
    assert "did not take equal" in refusal("sweep", M30, levels=taken)
    assert "no displacement" in refusal("sweep", M15, levels=lambda *k: [])
    assert "no structural confirmation" in refusal("sweep", M15, events=lambda t: [])
    # A move or break at the sweep itself came before it was over.
    same = levels(m, lambda zs, _: [z.model_copy(update={"detected_at": at}) for z in zs])
    assert "no displacement" in refusal("sweep", M15, levels=same)
    broke = [e.model_copy(update={"detected_at": at}) for e in m.events(at)]
    assert broke
    assert "no structural" in refusal("sweep", M15, events=lambda t: broke)


def test_the_consolidation_must_end_with_this_bar() -> None:
    bars = momentum_long()
    m = context(bars, "BULL_TREND").frames[M15]
    old = {"invalidated_at": m.closed_at - timedelta(minutes=15)}
    zones = lambda *k: [z.model_copy(update=old) for z in m.zones(*k)]  # noqa: E731
    assert "no close out of a consolidation" in refusal("momentum", M15, zones=zones)
    assert "only at the close" in why(run("momentum", bars[:-1]))


def test_confirmation_must_close_beyond_the_previous_bar() -> None:
    bars = breakout_long()[:-1]  # the previous bar has its high at 1015.7
    strategy = Breakout(cfg(), STUDY)
    for close, ok in ((1015.69, False), (1015.71, True)):
        f = history([*bars, (1015.1, close + 0.01, 1015.05, close, 20)]).at(
            SYM, START + timedelta(minutes=5 * len(bars) + 5), lambda d: None
        )
        assert (strategy.confirmed(f.frames[M5], L) is None) is ok


def test_half_a_previous_day_is_not_a_previous_day() -> None:
    c5 = candles(breakout_long())
    end = c5[-1].close_time
    del c5[100]
    c15 = resample(c5, M15, end, end)
    h = History({(SYM, M15): analyse(Bars.from_candles(c15), cfg().quant)}, cfg())
    m = h.at(SYM, c15[-1].close_time, lambda d: None).frames[M15]
    hit = Breakout(cfg(), STUDY)._last_breakout(m, L, timedelta(days=1))
    assert hit is not None
    assert hit[1] == "intraday high"


def test_strategies_only_use_the_context() -> None:
    """No clock, files, network, randomness or raw analysis in the strategy rules."""
    folder = Path(btcbot.strategies.__file__).parent
    for file in folder.glob("*.py"):
        tree = ast.parse(file.read_text("utf-8"))
        names = {
            a.name.split(".")[0]
            for n in ast.walk(tree)
            if isinstance(n, ast.Import)
            for a in n.names
        } | {
            (n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
        }
        assert not names & {"os", "random", "sqlite3", "httpx2", "requests", "socket", "time"}
        if file.name in {"context.py"}:
            continue
        used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        assert not used & {"_a", "_i", "_series", "_start", "now", "utcnow", "analyses"}, file.name


# ----------------------------------------------------------------- the contract
@pytest.mark.parametrize(
    "over",
    [
        {"risk": None},
        {"setup_id": None},
        {"regime": None},
        {"stop_loss": Decimal(2971)},  # the risk information describes another stop
        {"action": "NO_TRADE"},
    ],
)
def test_a_trade_signal_is_complete(over: dict[str, Any]) -> None:
    assert signal().risk is not None
    with pytest.raises(ValidationError):
        signal(**over)


def test_setups_in_both_directions_are_no_direction() -> None:
    class Both(Breakout):
        def find(self, ctx: StrategyContext, d: Direction) -> Any:
            s = Breakout.find(self, ctx, L)
            assert not isinstance(s, str)
            f = ctx.frames[M15]
            return replace(s, anchor=float(f.close[-1]) + (-9 if d is L else 9))

    s = Both(cfg(), STUDY).evaluate(context(breakout_long()))
    assert s.evidence == ("setups in both directions at once: no clear direction",)


@pytest.mark.parametrize(
    ("section", "over"),
    [
        ("pullback", {"min_atr": Decimal(3)}),
        ("pullback", {"min_pct": Decimal("0.4")}),
        ("strategies__common", {"min_stop_atr": Decimal(4)}),
        ("strategies__common", {"max_cost_r": Decimal(1)}),
        ("strategies__trend", {"rsi_min": Decimal(75)}),
        ("strategies__sweep", {"version": "one"}),
        ("tournament", {"min_trades": 10}),
    ],
)
def test_contradictory_settings_are_refused(section: str, over: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        cfg(**{section: over})


# -------------------------------------------------- E and F: the slower strategies
def test_drift_needs_both_returns_and_only_the_first_candle() -> None:
    bars = drift_long()
    close = context(bars).frames[H4].close
    for back in (169, 43):  # four weeks ago, one week ago
        higher = close.copy()
        higher[-back] = 2000
        assert "do not point this way" in refusal("drift", H4, close=higher)
    few = Drift(cfg(strategies__drift={"lookback_bars": 180}), STUDY)
    assert "fewer than 182 4H candles" in why(few.evaluate(context(bars, "BULL_TREND")))
    p = bars[-1][3]
    later = [*bars[:-2], *moves([(0, bars[-3][3]), (48, p + 8)])]
    end = later[-1][3]
    later += [
        (end, end + 0.2, end - 0.6, end - 0.4, 9),
        (end - 0.4, end + 2, end - 0.5, end + 1.9, 40),
    ]
    assert "started earlier" in why(run("drift", later))


def test_drift_week_against_month() -> None:
    f = SimpleNamespace(close=np.r_[np.full(118, 100.0), np.full(50, 120.0), 110.0])

    class Fake:
        close = f.close

        def __len__(self) -> int:
            return len(self.close)

    x: Any = Fake()
    assert drifting(x, L, 168) is False  # up in a month, down in the last week
    assert drifting(x, S, 168) is False
    assert drifting(x, L, 168, -2) is None  # one candle short
    assert drifting(x, L, 160) is False
    x.close = np.linspace(100, 110, 169)
    assert drifting(x, L, 168) is True
    assert drifting(x, S, 168) is False


def test_supertrend_against_a_calculation_by_hand() -> None:
    close = np.array([10, 11, 12, 13, 14, 9, 8, 9, 16.0])
    side = supertrend(close + 1, close - 1, close, 2, 1.0)
    # Bar 5 closes at 9: the line below was 14 - 2.25 = 11.75 (ATR 2.125, then 2.0625).
    assert np.array_equal(side, [np.nan, np.nan, 1, 1, 1, -1, -1, -1, 1], equal_nan=True)
    assert np.isnan(supertrend(close[:2], close[:2], close[:2], 2, 1.0)).all()


def test_supertrend_never_changes_a_known_value() -> None:
    x = np.cumsum(np.random.default_rng(3).normal(size=400)) + 500
    whole = supertrend(x + 1, x - 1, x, 10, 3.0)
    assert len(set(whole[20:])) == 2  # it does turn
    for n in (11, 12, 57, 200, 399):
        part = supertrend(x[:n] + 1, x[:n] - 1, x[:n], 10, 3.0)
        assert np.array_equal(part, whole[:n], equal_nan=True)


def test_superflip_needs_the_turn_and_the_long_average() -> None:
    bars = superflip_long()
    above = {"ema_trend": lambda x: x + 99}
    assert "wrong side" in refusal("superflip", H1, ind=above)
    assert "warm-up" in refusal("superflip", H1, ind={"ema_trend": lambda x: x * np.nan})
    slow = SuperFlip(cfg(strategies__superflip={"factor": Decimal(30)}), STUDY)
    assert "turned earlier" in why(slow.evaluate(context(bars, "BULL_TREND")))  # it never left
    assert "on the other side" in why(run("superflip", bars[:-14]))


def test_a_series_of_a_strategy_ends_with_the_frame_and_is_calculated_once() -> None:
    h, calls = history(superflip_long()), []

    def compute(high: Any, low: Any, close: Any) -> Any:
        calls.append(len(close))
        return close * 2

    early = h.at(SYM, START + timedelta(days=5), lambda d: None).frames[H1]
    late = h.at(SYM, START + timedelta(days=6), lambda d: None).frames[H1]
    a, b = early.derived("x", compute), late.derived("x", compute)
    assert (len(a), len(b)) == (len(early), len(late)) == (120, 144)
    assert np.array_equal(b, late.close * 2)
    assert len(calls) == 1
    with pytest.raises(ValueError, match="read-only"):
        a[0] = 1


@pytest.mark.parametrize("name", ["drift", "superflip", "chandelier", "follow", "atlas"])
def test_slow_strategies_report_the_room_but_do_not_need_it(name: str) -> None:
    far = cfg(strategies__common={"min_room_r": Decimal(99)})
    cls, make, primary = CASES[name]
    assert not cls.needs_room
    ctx = context(make(), primary)
    wall = SimpleNamespace(is_valid=True, price_low=float(make()[-1][3]) + 5, price_high=9999)
    frames: Any = {**ctx.frames, M30: Shadow(ctx.frames[M30], zones=lambda *k: [wall])}
    s = cls(far, STUDY).evaluate(replace(ctx, frames=frames))
    assert s.action is SignalAction.LONG, s.evidence
    assert s.risk is not None
    assert s.risk.room_r is not None
    assert 0 < s.risk.room_r < 1


def test_neighbours_of_a_strategy_without_room_leave_that_setting_out() -> None:
    names = slots(cfg())
    assert not [
        k for k in names if k.startswith(("drift min_room", "superflip min_room", "chandelier min"))
    ]
    assert sum(k.startswith("trend min_room") for k in names) == 2
    assert sum(k.startswith("drift ") for k in names) == 8


# ------------------------------------------------------------ Chandelier Exit
def test_chandelier_against_a_calculation_by_hand() -> None:
    close = np.array([10, 11, 12, 13, 9, 8, 12.0])
    line = chandelier(close + 1, close - 1, close, 2, 1.0)
    # True ranges 2, 2, 2, 2, 5, 2, 5; ATR(2) 2, 2, 2, 3.5, 2.75, 3.875 from bar 1 on.
    # Bar 4 closes at 9, through 13 - 2 = 11. SHORT line: 9 + 3.5; then 8 + 2.75.
    # Bar 6 closes at 12, through 10.75. LONG line: 12 - 3.875.
    assert line[2:].tolist() == [10, 11, -12.5, -10.75, 8.125]
    assert np.isnan(line[:2]).all()
    assert np.isnan(chandelier(close[:2], close[:2], close[:2], 2, 1.0)).all()


def test_chandelier_and_zlsma_never_change_a_known_value() -> None:
    x = np.cumsum(np.random.default_rng(3).normal(size=400)) + 500
    whole, average = chandelier(x + 1, x - 1, x, 18, 4.0), zlsma(x, 38)
    assert (whole[30:] > 0).any() and (whole[30:] < 0).any()  # it does turn
    for n in (18, 19, 57, 200, 399):
        part = chandelier(x[:n] + 1, x[:n] - 1, x[:n], 18, 4.0)
        assert np.array_equal(part, whole[:n], equal_nan=True)
        assert np.array_equal(zlsma(x[:n], 38), average[:n], equal_nan=True)


def test_the_chandelier_line_only_moves_towards_the_price() -> None:
    x = np.cumsum(np.random.default_rng(5).normal(size=900)) + 500
    line = chandelier(x + 1, x - 1, x, 18, 4.0)
    same = line[20:-1] * line[21:] > 0
    assert (np.diff(line[20:])[same] >= -1e-9).all()  # LONG rises; SHORT is negative: it falls


def test_zlsma_follows_a_straight_line_without_delay() -> None:
    x = 3 * np.arange(100.0) + 7
    assert zlsma(x, 38)[74:] == pytest.approx(x[74:])
    assert np.isnan(zlsma(x, 38)[:74]).all()
    y = np.random.default_rng(1).normal(size=120)

    def end(v: Any) -> float:
        return float(np.polyval(np.polyfit(np.arange(10), v[-10:], 1), 9))

    ends = np.array([end(y[: k + 1]) for k in range(9, 120)])
    assert zlsma(y, 10)[-1] == pytest.approx(2 * end(y) - end(ends))


def test_the_stop_is_the_line_itself_and_there_are_no_targets() -> None:
    s = run("chandelier")
    ctx = context(chandelier_long(), "BULL_TREND")
    strategy = Chandelier(cfg(), STUDY)
    line = strategy.line(ctx)
    assert line[-2] < 0 < line[-1]
    assert s.stop_loss == Decimal(str(round(line[-1], 8)))
    assert s.take_profits == ()
    bars = history(chandelier_long()).analyses[(SYM, H4)].bars
    assert np.array_equal(strategy.exit_line(bars)[: len(line)], line, equal_nan=True)
    with pytest.raises(NotImplementedError):
        Drift(cfg()).exit_line(bars)


def test_chandelier_needs_the_turn_the_average_and_a_near_line() -> None:
    bars = chandelier_long()
    assert "on the other side" in why(run("chandelier", bars[:-50]))
    p = bars[-1][3]
    later = [*bars, *moves([(0, p), (48, p + 6)])]
    assert "turned earlier" in why(run("chandelier", later))
    near = Chandelier(cfg(strategies__chandelier={"max_stop_atr": Decimal(4)}), STUDY)
    assert "outside 0.5-4" in why(near.evaluate(context(bars, "BULL_TREND")))
    slow = Chandelier(cfg(strategies__chandelier={"zlsma_bars": 90}), STUDY)
    assert "warm-up" in why(slow.evaluate(context(bars, "BULL_TREND")))


# ---------------------------------------------------------- following Bitcoin
def test_follow_needs_a_strong_bitcoin_and_a_coin_that_lags() -> None:
    bars = follow_long()
    own = last_move(context(bars).frames[H1])
    assert own is not None
    assert own == pytest.approx(0.3747, abs=1e-4)
    assert "Bitcoin moved +1.90 ATR" in why(run("follow", leader=leader(bars, 1.9)))
    assert "moved -4.00 ATR" in why(run("follow", leader=leader(bars, -4)))
    lazy = cfg(strategies__follow={"max_share": Decimal("0.05")})  # it moved 9% of Bitcoin
    assert "it has followed" in why(Follow(lazy, STUDY).evaluate(context(bars, "BULL_TREND")))
    assert "Bitcoin itself" in why(run("follow", leader=None))
    late = leader(bars[:-24])
    assert "not of the same hour" in why(run("follow", leader=late))


def test_a_move_is_measured_with_the_range_before_it() -> None:
    f = context(follow_long()).frames[H1]
    want = (f.close[-1] - f.close[-2]) / f.ind("atr")[-2]
    assert last_move(f) == pytest.approx(float(want))


def test_the_leader_is_the_last_closed_hour_of_bitcoin() -> None:
    c = cfg()

    def series(symbol: str, bars: list[Bar], tf: Timeframe) -> Any:
        c5 = [x.model_copy(update={"symbol": symbol}) for x in candles(bars)]
        end = c5[-1].close_time
        return analyse(Bars.from_candles(resample(c5, tf, end, end) if tf != M5 else c5), c.quant)

    waves = wave(600, 1000, 6, 96)
    found = {("ETHUSDT", tf): series("ETHUSDT", waves, tf) for tf in (M5, M15, M30, H1, H4)}
    found[SYM, H1] = series(SYM, wave(600, 2000, 9, 96), H1)
    h = History(found, c)
    t = START + timedelta(hours=40, minutes=35)
    f = h.at("ETHUSDT", t, lambda d: None).leader
    assert f is not None
    assert f.closed_at == START + timedelta(hours=40)
    assert float(f.close[-1]) > 1900  # of Bitcoin, not of the coin
    assert h.at(SYM, t, lambda d: None).leader is None  # Bitcoin does not follow itself
    # An hour without a new candle: stale, so no leader. The same without any candle.
    cut = {**found, (SYM, H1): series(SYM, wave(456, 2000, 9, 96), H1)}
    assert History(cut, c).at("ETHUSDT", t, lambda d: None).leader is None
    del cut[SYM, H1]
    assert History(cut, c).at("ETHUSDT", t, lambda d: None).leader is None
