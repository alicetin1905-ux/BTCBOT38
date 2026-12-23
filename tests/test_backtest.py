"""Phase 10: the simulation. No future, real costs, the same result every time."""

from __future__ import annotations

import itertools
import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from btcbot.backtest.identity import code_digest, data_digest
from btcbot.backtest.market import Tape
from btcbot.backtest.metrics import daily_returns, result
from btcbot.backtest.signals import (
    OWN_CHANGES,
    SHARED_CHANGES,
    analyses,
    part,
    scan,
    slots,
    windows,
)
from btcbot.backtest.simulate import Simulation, simulate
from btcbot.backtest.study import dearer
from btcbot.contracts.common import SignalAction, Timeframe
from btcbot.contracts.research import BacktestSegment, BacktestTrade, EquityPoint
from btcbot.contracts.trading import OrderType
from btcbot.data.resample import resample
from btcbot.execution.engine import PaperEngine
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository
from btcbot.strategies.catalog import STRATEGIES
from btcbot.strategies.trend import TrendFollowing
from tests.backtest_helpers import (
    DAY,
    DOWN,
    ETH,
    FLAT,
    FREE,
    M5,
    SOL,
    UP,
    D,
    T,
    idea,
    market,
    play,
    trade,
)
from tests.strategy_helpers import SYM, breakout_long, candles, cfg


# ----------------------------------------------------------- order of events
def test_a_signal_is_filled_at_the_next_open_and_never_before() -> None:
    """The bar that gave the signal, and its extremes, cannot be traded any more."""
    repo = market({T - M5: [(100, 120, 80, 100)], T: UP})
    (x,) = play([idea()], repo).trades
    assert x.signal_at == T
    assert x.opened_at >= T
    assert x.entry_price == 100  # the open of the bar that starts at T
    assert x.exits == ("TP1", "TP2", "TP3")
    assert x.net_r == D("0.4") * D("1.5") + D("0.3") * D("2.5") + D("0.3") * D("3.5")


def test_the_stop_comes_first_when_the_order_in_a_bar_is_unknown() -> None:
    both = [(100, 104, 97.5, 103.5)]  # through the stop and through TP1
    (x,) = play([idea()], market({T: both})).trades
    assert x.exits == ("STOP",)
    assert x.net_r == -1


def test_a_gap_past_the_stop_is_filled_at_the_gap() -> None:
    (x,) = play([idea()], market({T: [FLAT, (95, 96, 94, 95)]})).trades
    assert x.net_r == D("-2.5")


@pytest.mark.parametrize("seed", range(5))
def test_the_order_of_the_input_does_not_matter(seed: int) -> None:
    ideas = [
        idea(at=T + k * timedelta(hours=5), symbol=s, strategy=name)
        for k in range(6)
        for s in (ETH, SOL)
        for name in ("trend", "sweep")
    ]
    rows = {T + k * timedelta(hours=5): (UP if k % 2 else DOWN) for k in range(6)}
    repo = market(rows, (ETH, SOL))
    first = play(ideas, repo)
    random.Random(seed).shuffle(ideas)
    again = play(ideas, repo)
    assert len(first.trades) >= 5
    assert first == again
    opened = [x.opened_at for x in first.trades]
    assert opened == sorted(opened)


def test_what_comes_later_changes_nothing_before_it() -> None:
    """Cut the data anywhere: everything that had closed by then is identical."""
    ideas = [idea(at=T + k * timedelta(hours=7)) for k in range(10)]
    rows = {T + k * timedelta(hours=7): (DOWN if k % 3 else UP) for k in range(10)}
    repo = market(rows)
    whole = play(ideas, repo)
    assert len(whole.trades) >= 6
    for k in range(1, 10):
        cut = T + k * timedelta(hours=7)
        assert play(ideas, repo, end=cut).trades == [x for x in whole.trades if x.closed_at <= cut]


def test_only_signals_inside_the_period_are_traded() -> None:
    end = T + DAY
    ideas = [idea(at=T - 2 * DAY), idea(at=T), idea(at=end)]
    r = play(ideas, market({T: UP}), end=end)
    assert [x.signal_at for x in r.trades] == [T]
    assert r.signals == 1


def test_a_position_is_followed_until_the_tape_ends() -> None:
    """Signals stop at the end of the period; the position does not."""
    repo = market({T: [FLAT], T + 2 * DAY: UP[1:]})
    r = simulate([idea()], Tape(repo, FREE, T + 3 * DAY), FREE, (ETH,), T - DAY, T + DAY)
    (x,) = r.trades
    assert x.closed_at > T + 2 * DAY and r.open_at_end == 0


# --------------------------------------------------------------------- costs
def test_fees_and_slippage_on_every_fill() -> None:
    c = cfg(
        costs={"taker_fee_pct": "0.05", "maker_fee_pct": "0.02", "base_slippage_bps": "10"},
        backtest={"spread_bps": 0, "impact_coefficient": 0},
    )
    r = play([idea()], market({T: UP}), c)
    (x,) = r.trades
    q = x.quantity
    assert x.entry_price == D("100.1")  # 10 bps worse than the open
    # A target fills at its own price, without slippage, and pays the higher taker fee.
    entry_fee = x.entry_price * q * D("0.0005")
    assert entry_fee + 103 * q * D("0.0005") <= x.fees <= entry_fee + 107 * q * D("0.0005")
    assert x.slippage == D("0.1") * q
    assert x.net_pnl == x.gross_pnl - x.fees - x.slippage - x.funding
    assert r.ending_balance == 2000 + x.net_pnl
    assert (r.fees, r.slippage) == (x.fees, x.slippage)

    (y,) = play([idea()], market({T: DOWN}), c).trades
    out = D(98) * D("0.999")  # a stop is a market order: fee and slippage again
    assert y.slippage == (D("0.1") + 98 - out) * y.quantity
    assert y.fees == (y.entry_price + out) * y.quantity * D("0.0005")


def test_funding_is_charged_and_unknown_moments_are_counted() -> None:
    repo = market({T: [FLAT], T + timedelta(hours=9): [(100, 108, 99.9, 107)]})
    at = datetime(2026, 6, 10, 16, tzinfo=UTC)  # the only 8 hour moment while it is open
    (x,) = play([idea()], repo).trades
    assert x.funding == 0 and x.missing_funding == 1
    tape = Tape(repo, FREE, T + 4 * DAY)
    tape._funding[ETH] = {at: D("0.001")}
    r = simulate([idea()], tape, FREE, (ETH,), T, T + 4 * DAY)
    (y,) = r.trades
    assert y.missing_funding == 0
    assert y.funding == y.quantity * 100 * D("0.001")
    assert r.funding == y.funding
    nine = timedelta(hours=9)
    both = play([idea(), idea(at=T + DAY)], market({T + nine: UP, T + DAY + nine: UP}), cfg())
    assert len(both.trades) == 2
    assert both.missing_funding == sum(t.missing_funding for t in both.trades) >= 2
    assert both.fees == sum(t.fees for t in both.trades) > 0
    assert y.net_pnl == x.net_pnl - y.funding


def test_slippage_uses_earlier_bars_only() -> None:
    quiet = Tape(market(), cfg(), T + DAY)
    now = Tape(market({T: [(100, 150, 50, 100)]}), cfg(), T + DAY)
    earlier = Tape(market({T - M5: [(100, 101, 99, 100)]}), cfg(), T + DAY)
    size = D(2000)
    base = quiet.slippage_bps(ETH, T, size)
    assert base is not None
    assert now.slippage_bps(ETH, T, size) == base
    more = earlier.slippage_bps(ETH, T, size)
    assert more is not None and more > base
    # 0.5 bps for half the spread, and 20 bps range x sqrt(2000 / 100,045).
    assert float(base) == pytest.approx(0.5 + 20 * (2000 / 100045) ** 0.5, rel=1e-4)
    larger = quiet.slippage_bps(ETH, T, 4 * size)
    assert larger is not None and float(larger - D("0.5")) == pytest.approx(
        2 * float(base - D("0.5"))
    )
    assert quiet.slippage_bps(ETH, T - 100 * DAY, size) is None  # nothing known
    step = quiet.step(ETH, T, size)
    assert step is not None and step.slippage_bps == base


def test_the_risk_engine_knows_the_slippage_when_it_sizes() -> None:
    """Otherwise a position in a thin market is too large for its real loss at the stop."""
    c = cfg(risk={"max_margin_per_trade_pct": 20})
    thin = market({T: DOWN}, volume="1.5")
    seen = []
    submit = PaperEngine.submit

    def spy(self: PaperEngine, p: Any, e: Any, at: Any) -> Any:
        seen.append(e.slippage_bps)
        return submit(self, p, e, at)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(PaperEngine, "submit", spy)
        play([idea()], thin, c)
    assert seen == [Tape(thin, c, T + DAY).slippage_bps(ETH, T, D(2000))]
    assert seen[0] is not None and seen[0] > 2


def test_market_impact_makes_a_fill_worse_and_never_better() -> None:
    dear = cfg(
        costs={"taker_fee_pct": 0, "maker_fee_pct": 0, "base_slippage_bps": "2"},
        backtest={"spread_bps": 40, "impact_coefficient": 0},
    )
    (x,) = play([idea()], market({T: UP}), dear).trades
    assert x.entry_price == D("100.2")  # 20 bps: more than the standard 2
    cheap = cfg(
        costs={"taker_fee_pct": 0, "maker_fee_pct": 0, "base_slippage_bps": "2"},
        backtest={"spread_bps": 0, "impact_coefficient": 0},
    )
    (y,) = play([idea()], market({T: UP}), cheap).trades
    assert y.entry_price == D("100.02")


def test_dearer_multiplies_every_cost_and_nothing_else() -> None:
    c, d = cfg(), dearer(cfg(), D("1.5"))
    assert d.costs.taker_fee_pct == c.costs.taker_fee_pct * D("1.5")
    assert d.costs.maker_fee_pct == c.costs.maker_fee_pct * D("1.5")
    assert d.costs.base_slippage_bps == c.costs.base_slippage_bps * D("1.5")
    assert d.backtest.spread_bps == c.backtest.spread_bps * D("1.5")
    assert d.backtest.impact_coefficient == c.backtest.impact_coefficient * D("1.5")
    same = d.model_copy(update={"costs": c.costs, "backtest": c.backtest})
    assert same == c
    rebate = cfg(costs={"maker_fee_pct": "-0.01"})
    assert dearer(rebate, D(2)).costs.maker_fee_pct == D("-0.01")


def test_limit_orders_may_not_fill() -> None:
    away = [(100.5, 101, 100.4, 101)] * 200  # leaves without coming back in time
    r = play([idea()], market({T: away}), order_type=OrderType.LIMIT)
    assert r.trades == []
    assert sum(v for k, v in r.refusals.items() if k.startswith("not filled")) == 1


# -------------------------------------------------------------- the account
def test_a_setup_is_traded_once_and_refusals_are_counted_once() -> None:
    again = [idea(at=T + k * M5, setup="one") for k in range(5)]
    r = play(again, market({T: DOWN}))
    assert len(r.trades) == 1
    assert r.signals == 1
    tiny = [idea(at=T + k * M5, setup="two", stop=30) for k in range(5)]
    refused = play(tiny, market())
    assert refused.trades == []
    assert refused.refusals and set(refused.refusals.values()) == {1}


def test_an_open_position_is_valued_and_not_counted_as_a_trade() -> None:
    r = play([idea()], market({T: [(100, 101, 99.9, 101)]}), end=T + M5)
    assert r.trades == []
    assert r.open_at_end == 1
    assert r.ending_balance > 2000
    figures = figure(r)
    assert figures.total_trades == 0
    assert figures.net_pnl == r.ending_balance - 2000
    assert figures.win_rate is None


def test_missing_candles_are_not_filled_in() -> None:
    gap = [T + k * M5 for k in range(1, 4)]
    repo = market({T: [FLAT], T + 4 * M5: DOWN}, without=gap)
    (x,) = play([idea()], repo).trades
    assert x.exits == ("STOP",)
    assert x.data_gaps >= 1
    assert x.closed_at > T + 4 * M5


def test_the_curve_shows_the_drawdown_inside_a_day() -> None:
    dip = [(100, 100.1, 98.2, 98.3), (98.3, 108, 98.3, 107)]
    r = play([idea()], market({T: dip}))
    (point,) = r.equity
    assert point.day == T.date()
    assert point.equity == r.ending_balance > 2000
    # The largest margin is 20% at 5 times: a position of 2,000 that was 1.7 lower.
    assert point.drawdown_pct == pytest.approx(1.7, abs=0.01)
    assert r.max_drawdown_pct == point.drawdown_pct


def test_a_bar_that_ends_at_midnight_belongs_to_the_day_it_ends() -> None:
    last = datetime(2026, 6, 10, 23, 55, tzinfo=UTC)
    r = play([idea(at=last)], market({last: [(100, 100.1, 97, 98)]}))
    assert [p.day for p in r.equity] == [T.date()]


# --------------------------------------------------------- contract details
def test_contract_steps_come_from_earlier_candles() -> None:
    tape = Tape(market({T + DAY: [(100.03, 100.07, 99.97, 100.01)]}), cfg(), T + 4 * DAY)
    i = tape.instrument(ETH, T)
    assert i is not None
    assert (i.tick_size, i.qty_step, i.min_order_qty) == (D("0.1"), D("0.1"), D("0.1"))
    assert i.max_order_qty == D("1000.5")
    assert i.retrieved_at <= T
    assert i.max_leverage == cfg().risk.max_leverage


def test_too_little_history_means_no_trade() -> None:
    r = play([idea()], market({T: UP}, before=2))
    assert r.trades == []
    assert dict(r.refusals) == {"too few candles to know the contract steps": 1}
    # The week starts 6 days before T: 1,152 bars are enough and 864 are not.
    enough = Tape(market(before=10), cfg(), T + DAY).instrument(ETH, T)
    few = Tape(market(before=9), cfg(), T + DAY).instrument(ETH, T)
    assert enough is not None and few is None


# -------------------------------------------------------------------- figures
def figure(sim: Simulation, c: Any = FREE) -> Any:
    return result(
        sim,
        c,
        run_id="r",
        strategy=("trend", "0.1.0"),
        data_id="d",
        code="c",
        segment=BacktestSegment.FULL,
        limitations=(),
    )


def hand(rs: list[float], days: int = 400) -> Simulation:
    trades = [trade(r, T + 7 * k * DAY) for k, r in enumerate(rs)]
    balance, curve = D(2000), []
    for x in trades:
        balance += x.net_pnl
        curve.append(EquityPoint(day=x.closed_at.date(), equity=balance, drawdown_pct=0))
    return Simulation(
        T, T + days * DAY, trades=trades, equity=curve, ending_balance=balance, max_drawdown_pct=5
    )


def test_figures_by_hand() -> None:
    x = figure(hand([2, -1, 1, -1, 0]))
    assert (x.total_trades, x.winning_trades, x.losing_trades) == (5, 2, 2)
    assert x.net_pnl == 10 and x.return_pct == 0.5
    assert x.win_rate == 0.4
    assert (x.average_win, x.average_loss, x.expectancy) == (15, -10, 2)
    assert x.expectancy_r == pytest.approx(0.2)
    assert x.profit_factor == pytest.approx(1.5)
    assert x.expectancy_low is None  # five weeks say nothing about chance
    assert x.by_direction["LONG"].trades == 5
    assert set(x.by_month) == {"2026-06", "2026-07"}
    assert x.calmar == pytest.approx(((2010 / 2000) ** (365 / 400) - 1) * 100 / 5)
    daily = daily_returns(hand([2, -1]).equity, T.date(), T.date() + 8 * DAY, 2000)
    assert daily == pytest.approx([0.01, 0, 0, 0, 0, 0, 0, -10 / 2020, 0])
    assert x.sharpe is not None and x.sharpe > 0
    assert x.sortino is not None and x.sortino > x.sharpe
    every_day = np.zeros(401)
    for k, (gain, before) in enumerate([(20, 2000), (-10, 2020), (10, 2010), (-10, 2020)]):
        every_day[7 * k] = gain / before
    average, below = every_day.mean(), np.sqrt((np.minimum(every_day, 0) ** 2).mean())
    assert x.sharpe == pytest.approx(average / every_day.std(ddof=1) * 365**0.5, rel=0.01)
    assert x.sortino == pytest.approx(average / below * 365**0.5, rel=0.01)


def test_the_gross_result_adds_back_every_cost() -> None:
    sim = hand([1, 1])
    sim.fees, sim.slippage, sim.funding = D(3), D(2), D(-1)  # funding received
    x = figure(sim)
    assert (x.net_pnl, x.gross_pnl) == (20, 24)


def test_figures_that_do_not_exist_stay_empty() -> None:
    none = figure(hand([]))
    assert none.net_pnl == 0
    assert (none.win_rate, none.expectancy_r, none.profit_factor, none.sharpe) == (None,) * 4
    good = figure(hand([1, 2], days=100))
    assert good.profit_factor is None  # no losses yet
    assert good.calmar is None  # less than a year
    short = figure(hand([1, -2], days=29))
    assert (short.sharpe, short.sortino) == (None, None)  # less than a month


def test_a_journal_line_must_add_up() -> None:
    x = trade(1).model_dump()
    for bad in ({"fees": D(1)}, {"closed_at": T - DAY}, {"signal_at": T + DAY}):
        with pytest.raises(ValidationError):
            BacktestTrade.model_validate({**x, **bad})


# -------------------------------------------------------------------- signals
def store(path: Path, days: int = 2) -> str:
    """The breakout situation of day 2, stored as candles."""
    c5 = candles(breakout_long())
    conn = connect(path)
    repo = MarketRepository(conn)
    repo.upsert_candles(c5)
    for tf in (Timeframe.M15, Timeframe.M30, Timeframe.H1, Timeframe.H4):
        repo.upsert_candles(resample(c5, tf, c5[-1].close_time, c5[-1].close_time))
    conn.close()
    return str(path)


class Loud(TrendFollowing):
    """Speaks at every moment, so that every moment can be compared."""

    def evaluate(self, ctx: Any) -> Any:
        base = idea(at=ctx.as_of, symbol=ctx.symbol).signal
        close = ctx.frames[self.tf_entry].last_close
        note = f"{close} {ctx.snapshot_id} {len(ctx.frames[self.tf_entry])}"
        return base.model_copy(update={"evidence": (note,), "snapshot_id": ctx.snapshot_id})


def test_decisions_are_the_same_without_the_later_candles(tmp_path: Path) -> None:
    c = cfg()
    repo = MarketRepository(connect(store(tmp_path / "a.sqlite")))
    start = candles(breakout_long())[0].open_time
    end = start + len(breakout_long()) * M5
    loud = {"loud": Loud(c)}
    all_of_it = scan(analyses(repo, c, (SYM,), start, end), c, loud, (SYM,), start, end)
    said = {x.signal.as_of: x for x in all_of_it.ideas["loud"]}
    assert min(said) == start + M5  # the first close, not the start
    assert max(said) == end
    assert all_of_it.evaluations == len(said) == len(breakout_long())
    for t in list(said)[60::60]:  # after the first 4H candle
        alone = scan(analyses(repo, c, (SYM,), start, t), c, loud, (SYM,), t - M5, t)
        assert alone.ideas["loud"] == [said[t]]


def test_one_broken_strategy_does_not_stop_the_others(tmp_path: Path) -> None:
    class Broken(Loud):
        def evaluate(self, ctx: Any) -> Any:
            raise ZeroDivisionError

    c = cfg()
    repo = MarketRepository(connect(store(tmp_path / "a.sqlite")))
    start = candles(breakout_long())[0].open_time
    found = analyses(repo, c, (SYM,), start, start + DAY)
    r = scan(found, c, {"b": Broken(c), "l": Loud(c)}, (SYM, "XRPUSDT"), start, start + DAY)
    assert len(r.ideas["l"]) == 288
    assert dict(r.errors) == {"b: ZeroDivisionError": 288}


def test_the_cache_gives_back_exactly_what_was_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from btcbot.backtest import signals

    monkeypatch.setattr(signals, "slots", lambda c, n, only: {"loud": Loud(c)})
    db, c, cache = store(tmp_path / "a.sqlite"), cfg(), tmp_path / "cache"
    start = candles(breakout_long())[0].open_time
    a = part(db, c, (SYM,), start, start + DAY, False, cache)
    assert len(list(cache.iterdir())) == 1
    monkeypatch.setattr(signals, "scan", None)  # a second calculation would fail
    assert part(db, c, (SYM,), start, start + DAY, False, cache) == a
    # One changed candle is other data: the stored answer is not used.
    conn = connect(db)
    conn.execute("UPDATE candles SET volume='11' WHERE open_time_ms = (SELECT min(open_time_ms)"
                 " FROM candles)")  # fmt: skip
    conn.close()
    with pytest.raises(TypeError):
        part(db, c, (SYM,), start, start + DAY, False, cache)


def test_the_cache_is_not_used_for_anything_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from btcbot.backtest import signals
    from btcbot.backtest.signals import Found

    db, c, cache = store(tmp_path / "a.sqlite"), cfg(), tmp_path / "cache"
    monkeypatch.setattr(signals, "scan", lambda *a: Found())
    start = candles(breakout_long())[0].open_time

    def files(c: Any = c, end: datetime = start + DAY) -> int:
        part(db, c, (SYM,), start, end, False, cache)
        return len(list(cache.iterdir()))

    raw = c.model_dump()
    raw["strategies"]["common"]["min_room_r"] = 1.7
    changed = type(c).model_validate(raw)
    assert files() == files() == 1
    assert files(changed) == 2
    assert files(end=start + DAY / 2) == 3
    assert files(end=start + DAY - timedelta(seconds=1)) == 4  # the same candles, less asked
    monkeypatch.setattr(signals, "code_digest", lambda *a: "changed")
    assert files() == 5


def test_an_analysis_holds_no_candle_that_closes_after_its_end(tmp_path: Path) -> None:
    repo = MarketRepository(connect(store(tmp_path / "a.sqlite")))
    start = candles(breakout_long())[0].open_time
    end = start + timedelta(hours=20)
    for (_, tf), a in analyses(repo, cfg(), (SYM,), start, end).items():
        assert a.bars.close_time(len(a.bars) - 1) == end, tf


def test_every_part_starts_with_the_same_length_of_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from btcbot.backtest import signals

    asked = []
    monkeypatch.setattr(signals, "analyses", lambda *a: asked.append(a[3:]))
    monkeypatch.setattr(signals, "scan", lambda *a: signals.Found())
    part(store(tmp_path / "a.sqlite"), cfg(), (SYM,), T, T + DAY, False, None)
    assert asked == [(T - cfg().backtest.context_days * DAY, T + DAY)]


def test_checks_without_history_are_named() -> None:
    for s in slots(cfg(), False).values():
        assert {x.value for x in s.without} == {"MICROSTRUCTURE", "EVENT_RISK"}


def test_neighbours_differ_in_one_setting_only() -> None:
    c = cfg()
    found = slots(c)
    for cls in STRATEGIES:
        base = found[cls.id]
        assert base.parameter_hash() == cls(c).parameter_hash() or base.without
        near = {k: s for k, s in found.items() if k.startswith(cls.id + " ")}
        changes = SHARED_CHANGES | OWN_CHANGES[cls.id]
        idle = [("min_room_r", not cls.needs_room), ("stop_buffer_atr", cls.exact_stop)]
        changes = {k: v for k, v in changes.items() if (k, True) not in idle}
        assert len(near) == sum(len(v) - 1 for v in changes.values())
        for k, s in near.items():
            a, b = base.parameters(), s.parameters()
            different = [
                (part_, name)
                for part_ in ("own", "common")
                for name in a[part_]
                if a[part_][name] != b[part_][name]
            ]
            assert [name for _, name in different] == [k.split()[1].split("=")[0]], k
            assert {x: a[x] for x in a if x not in ("own", "common")} == {
                x: b[x] for x in b if x not in ("own", "common")
            }
    assert set(slots(c, False)) == {cls.id for cls in STRATEGIES}


def test_windows_cover_the_period_once() -> None:
    w = windows(T, T + 100 * DAY, 30)
    assert w[0][0] == T and w[-1][1] == T + 100 * DAY
    assert all(a[1] == b[0] for a, b in itertools.pairwise(w))


# ------------------------------------------------------------------- identity
def test_the_identity_covers_code_and_data(tmp_path: Path) -> None:
    conn = connect(store(tmp_path / "a.sqlite"))
    start = candles(breakout_long())[0].open_time

    def digest(**over: Any) -> str:
        base = {"symbols": (SYM,), "timeframes": ("5",), "start": start, "end": start + DAY}
        return data_digest(conn, **{**base, **over})

    first = digest()
    assert digest() == first
    assert digest(end=start + DAY + M5) != first
    assert digest(timeframes=("15",)) != first
    conn.execute("INSERT INTO funding_rates (symbol, funding_time_ms, funding_rate, source,"
                 " source_ts_ms, ingest_ts_ms) VALUES (?,?,'0.0001','bybit.rest',0,0)",
                 (SYM, int((start + M5).timestamp() * 1000)))  # fmt: skip
    assert digest() != first
    assert code_digest(("quant",)) != code_digest(("regime",))
    assert SignalAction.LONG.value == "LONG"


def test_prices_are_the_same_bars_as_candles() -> None:
    repo = market({T: UP})
    a, b = T - DAY, T + DAY
    full = repo.get_candles(ETH, Timeframe.M5, a, b)
    assert repo.prices(ETH, Timeframe.M5, a, b) == {
        c.open_time: (c.open, c.high, c.low, c.close, c.volume) for c in full
    }
    assert all(isinstance(x, Decimal) for x in repo.prices(ETH, Timeframe.M5, T, T + M5)[T])


def test_the_tape_ends_where_it_says() -> None:
    hours = Tape(market(after=2), cfg(), T).hourly(ETH)
    assert hours is not None and hours.close_time(len(hours) - 1) == T
    tape = Tape(market(), cfg(), T)
    assert tape.bar(ETH, T - M5) is not None
    assert tape.bar(ETH, T) is None
    assert tape.step(ETH, T, D(1)) is None
    hourly = tape.hourly(ETH)
    assert hourly is not None and hourly.close_time(len(hourly.close) - 1) <= T


# --------------------------------------------------- a stop that the strategy moves
class _Line:
    """A strategy whose line is known: the value of each 4H bar counts after its close."""

    def __init__(self, levels: dict[datetime, float]) -> None:
        self.levels = levels

    def exit_line(self, bars: Any) -> Any:
        return np.array([self.levels.get(t, np.nan) for t in bars.open_time])


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_a_line_moves_the_stop_from_the_close_of_its_candle(side: str) -> None:
    s = 1 if side == "LONG" else -1

    def row(a: float, b: float, c: float, d: float) -> Any:
        return (a, b, c, d) if s > 0 else (200 - a, 200 - c, 200 - b, 200 - d)

    start, four = datetime(2026, 6, 10, 12, tzinfo=UTC), timedelta(hours=4)
    up = [row(100, 104.1, 99.9, 104)] + [row(104, 104.1, 103.9, 104)] * 60
    repo = market({start: up})
    fives = repo.get_candles(ETH, Timeframe.M5)
    end = fives[-1].close_time
    repo.upsert_candles(resample(fives, Timeframe.H4, end, end))
    signal = idea(side, at=start).signal
    risk = signal.risk
    assert risk is not None
    bare = signal.model_copy(
        update={"take_profits": (), "risk": risk.model_copy(update={"reward_to_risk": ()})}
    )
    # The candle 12:00-16:00 says 102: that counts from 16:00. A line of the other side is no stop.
    levels = {start: 100 + 2 * s, start - four: -(100 - s)}
    lines: Any = {
        "trend": _Line({t: s * abs(v) if v > 0 else -s * abs(v) for t, v in levels.items()})
    }
    (x,) = play([replace(idea(side, at=start), signal=bare)], repo, exits=lines).trades
    assert x.exits == ("STOP",)
    assert x.closed_at == start + 61 * M5 + M5  # 104 until 17:05, then the market is flat at 100
    assert x.net_r == 0  # a gap from 104 to 100: filled at the open, not at 102
    with pytest.raises(KeyError):
        play([replace(idea(side, at=start), signal=bare)], repo)
