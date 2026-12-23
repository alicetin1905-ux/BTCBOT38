"""The score of ATLAS and the strategy that enters on it (RESEARCH_LOG.md, round 6)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from typing import Any

import numpy as np
import pytest

from btcbot.backtest.signals import slots
from btcbot.contracts.common import SignalAction, Timeframe
from btcbot.strategies import atlas as strategy_module
from btcbot.strategies.atlas import Atlas, atlas_at, closed
from btcbot.strategies.atlas_score import LOADED, MIN_CANDLES, Candles, Score, score, vote
from btcbot.strategies.context import StrategyContext
from tests.atlas_helpers import FIRST, SCORES, STOPS, random_walk
from tests.quant_helpers import START
from tests.strategy_helpers import STUDY, SYM, atlas_long, cfg, context, history, mirror

TWO = timedelta(hours=2)
EXPECTED = [int(x) for x in SCORES.split()]


@lru_cache(maxsize=1)
def walk() -> Any:
    return history(random_walk())


def at(k: int, later: timedelta = timedelta(0)) -> tuple[StrategyContext, datetime]:
    """What is known ``later`` than the close of 2H candle ``k``, counted from the start."""
    t = START + k * TWO
    return walk().at(SYM, t + later, lambda d: None), t


def said(s: Any) -> str:
    assert s.action is SignalAction.NO_TRADE, s.evidence
    return " | ".join(s.evidence)


# ---------------------------------------------------- the same as the original
def test_every_score_equals_that_of_the_original_code() -> None:
    got = [atlas_at(*at(FIRST + i)) for i in range(len(EXPECTED))]
    assert [g and g.total for g in got] == EXPECTED
    assert min(EXPECTED) < -80
    assert max(EXPECTED) > 80


def test_atr_line_and_trim_equal_the_original_code() -> None:
    sides = set()
    for k, (long, short, spread, trim) in STOPS.items():
        ctx, t = at(k)
        s, close = atlas_at(ctx, t), float(ctx.frames[Timeframe.H1].close[-1])
        assert s is not None
        assert (s.atr, s.trim) == pytest.approx((spread, trim), abs=1e-8)
        line = abs(s.line)
        below = min(close - 1.5 * s.atr, line) if 0 < s.line < close else close - 1.5 * s.atr
        above = max(close + 1.5 * s.atr, line) if -s.line > close else close + 1.5 * s.atr
        assert (close - below, above - close) == pytest.approx((long, short), abs=1e-8)
        sides.add((s.line > 0, max(long, short) > 1.5 * spread + 1e-6, trim < 1))
    assert len(sides) >= 4  # both sides, with and without the line, with and without a trim


@pytest.mark.parametrize("minutes", [5, 55, 60, 115])
def test_a_score_does_not_know_what_came_after_it(minutes: int) -> None:
    """Between two closes, and seen from the next one, the score stays that of its own close."""
    for k in (FIRST, *sorted(STOPS)):
        ctx, t = at(k, timedelta(minutes=minutes))
        assert atlas_at(ctx, t) == atlas_at(*at(k))
        ctx, _ = at(k + 1)
        assert atlas_at(ctx, t) == atlas_at(*at(k))


def test_only_candles_closed_by_then_count() -> None:
    ctx, t = at(FIRST + 41, timedelta(minutes=30))
    for tf in (Timeframe.M30, Timeframe.H1, Timeframe.H4):
        f = ctx.frames[tf]
        for back in range(6):
            u = t - back * TWO
            n = closed(f, u)
            assert f.opened(n - 1) + tf.duration <= u < f.opened(n - 1) + 2 * tf.duration


def test_as_many_candles_as_the_page_loads() -> None:
    """500 with the one that is still forming; older ones change nothing."""
    assert LOADED == 499
    long, votes = candles(700), [vote(candles(700))]
    recent = Candles(long.high[-499:], long.low[-499:], long.close[-499:], long.volume[-499:])
    assert score(long, 5, (1100, 1090, 1095), votes) == score(recent, 5, (1100, 1090, 1095), votes)


def test_a_score_is_calculated_once(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, t = at(FIRST + 7)
    first = atlas_at(ctx, t)
    monkeypatch.setattr(strategy_module, "score", lambda *_: pytest.fail("again"))
    assert atlas_at(at(FIRST + 7, timedelta(minutes=35))[0], t) is first


# ------------------------------------------------------------ too little is nothing
def test_there_is_no_score_before_enough_candles() -> None:
    assert FIRST == MIN_CANDLES
    ctx, t = at(FIRST - 1)
    assert atlas_at(ctx, t) is None
    assert "warm-up" in said(Atlas(cfg(), STUDY).evaluate(context(atlas_long()[-2000:])))


def test_the_day_before_must_be_complete() -> None:
    """The pivot needs all of the last day: a chart that starts in it gives no score."""
    ctx, t = at(FIRST + 5)
    f = ctx.frames[Timeframe.H1]
    day = int(f.since(t.replace(hour=0) - timedelta(days=1)))
    real = f.since

    class Later:
        def __getattr__(self, name: str) -> Any:
            return getattr(f, name)

        def since(self, x: datetime) -> int:
            return day + 1 if x.hour == 0 else real(x)

        def once(self, _: str, compute: Any) -> Any:
            return compute()

    frames: Any = {**ctx.frames, Timeframe.H1: Later()}
    assert atlas_at(replace(ctx, frames=frames), t) is None


def candles(n: int, step: float = 0.5) -> Candles:
    wave = 3 * np.sin(np.arange(n) / 5.0)
    close = 1000 + step * np.arange(n) + wave
    return Candles(close + 1, close - 1, close, np.full(n, 10.0))


def test_a_chart_votes_only_with_enough_candles() -> None:
    assert vote(candles(208)) is None
    assert vote(candles(209)) == 4
    assert vote(candles(600, -0.5)) == -4


def total(votes: list[int | None], step: float = 0.5) -> Score:
    s = score(candles(300, step), 5, (1100, 1090, 1095), votes)
    assert s is not None
    return s


def test_other_charts_only_take_away() -> None:
    alone = total([])
    assert alone.total > 25
    assert total([None, None]) == total([4, 4, 4]) == total([-2, 2, 0]) == alone
    assert total([-4, -4, -4]).trim == pytest.approx(0.65)
    assert total([-4, None, 0]).trim == pytest.approx(1 - 0.35 / 2)  # of those that vote
    assert total([-4, -4, -4]).total == pytest.approx(0.65 * alone.total, abs=1)
    down = total([], -0.5)
    assert down.total < -25
    assert total([4, 4, 4], -0.5).trim == pytest.approx(0.65)
    assert total([-4, -4, -4], -0.5) == down


def test_flat_prices_and_no_volume_do_not_break_the_score() -> None:
    flat = np.full(300, 100.0)
    s = score(Candles(flat, flat, flat, np.zeros(300)), 3, (100, 100, 100), [])
    assert s is not None
    assert -100 <= s.total <= 100


# --------------------------------------------------------------------- the strategy
def with_scores(monkeypatch: pytest.MonkeyPatch, now: int, before: int, **over: Any) -> Any:
    """The situation of ``atlas_long`` with other scores."""
    real = atlas_at

    def fake(ctx: StrategyContext, t: datetime) -> Score | None:
        s = real(ctx, t)
        assert s is not None
        last = t + TWO > ctx.frames[Timeframe.H1].closed_at
        return replace(s, total=now if last else before, **over)

    monkeypatch.setattr(strategy_module, "atlas_at", fake)
    return Atlas(cfg(), STUDY).evaluate(context(atlas_long()))


@pytest.mark.parametrize(
    ("now", "before", "action"),
    [
        (25, 24, "LONG"),
        (24, 0, "NO_TRADE"),
        (90, 25, "NO_TRADE"),  # it was there already
        (25, -25, "LONG"),  # straight from the other zone
    ],
)
def test_the_entry_is_the_first_close_in_the_zone(
    monkeypatch: pytest.MonkeyPatch, now: int, before: int, action: str
) -> None:
    assert with_scores(monkeypatch, now, before).action.value == action


def test_the_stop_is_that_of_atlas(monkeypatch: pytest.MonkeyPatch) -> None:
    close = float(context(atlas_long()).frames[Timeframe.H1].close[-1])

    def stop(line: float) -> float:
        s = with_scores(monkeypatch, 30, 0, atr=4.0, line=line)
        assert s.stop_loss is not None, s.evidence
        monkeypatch.undo()
        return float(s.stop_loss)

    assert stop(close - 9) == pytest.approx(close - 9)  # the line is further away
    assert stop(close - 3) == pytest.approx(close - 6)  # 1.5 ATR is further away
    assert stop(-(close + 9)) == pytest.approx(close - 6)  # the line of a SHORT says nothing
    assert stop(-(close - 9)) == pytest.approx(close - 6)  # wherever it is
    assert stop(close + 1) == pytest.approx(close - 6)  # a line beyond the price neither


def test_settings_do_what_they_say() -> None:
    ctx = context(atlas_long())

    def run(**over: Any) -> Any:
        return Atlas(cfg(strategies__atlas=over), STUDY).evaluate(ctx)

    normal = run()
    assert normal.action is SignalAction.LONG
    assert "ATLAS score is +38" in said(run(min_score=39))
    wide = run(stop_atr=Decimal(3))
    assert wide.stop_loss < normal.stop_loss
    assert "outside" in said(run(max_stop_atr=Decimal("0.6")))
    buffered = cfg(strategies__common={"stop_buffer_atr": Decimal("0.4")})
    assert Atlas(buffered, STUDY).evaluate(ctx).stop_loss == normal.stop_loss


def test_short_uses_the_negative_limit() -> None:
    ctx = context(mirror(atlas_long()))
    assert Atlas(cfg(), STUDY).evaluate(ctx).action is SignalAction.SHORT
    strict = Atlas(cfg(strategies__atlas={"min_score": 40}), STUDY)
    assert "SHORT: the ATLAS score is -27" in said(strict.evaluate(ctx))


def test_the_neighbours_are_those_of_the_research_log() -> None:
    assert set(slots(cfg(), only="atlas")) == {
        "atlas", "atlas min_score=35", "atlas min_score=45", "atlas stop_atr=1.25",
        "atlas stop_atr=2.0", "atlas confirm_min_body=0.4", "atlas confirm_min_body=0.6",
    }  # fmt: skip
