"""Phase 10: statistics, verdicts, the final test period, storage, report and commands."""

from __future__ import annotations

import csv
import json
import math
import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from statistics import NormalDist
from typing import Any

import numpy as np
import pytest

from btcbot.backtest import __main__ as cli
from btcbot.backtest import study as studies
from btcbot.backtest.recording import record
from btcbot.backtest.report import html, write_csv
from btcbot.backtest.signals import Found, slots
from btcbot.backtest.statistics import (
    deflated_sharpe,
    mean_interval,
    monte_carlo,
    overfit_probability,
)
from btcbot.backtest.study import StudyError, final_test, leakage, run_study
from btcbot.backtest.validation import (
    adverse_funding,
    judge,
    judge_holdout,
    ready_for_holdout,
    sample,
    shuffled,
    study,
    walk_forward,
)
from btcbot.config.loader import load_config
from btcbot.config.models import AppConfig, ValidationConfig
from btcbot.contracts.common import SignalAction, Timeframe
from btcbot.contracts.research import (
    BacktestRun,
    BacktestTrade,
    EquityPoint,
    MonteCarloSummary,
    Outcome,
    Sample,
    StageVerdict,
    StrategyStudy,
    ValidationStage,
)
from btcbot.contracts.trading import OrderType
from btcbot.data.resample import resample
from btcbot.storage.backtest_repo import BacktestRepository, HoldoutUsedError
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.strategy_repo import NotReproducibleError, StrategyRepository
from btcbot.strategies.catalog import STRATEGIES
from btcbot.tournament.governance import Registry
from tests.backtest_helpers import DAY, FREE, D, T, idea, trade
from tests.quant_helpers import candle
from tests.strategy_helpers import cfg, wave
from tests.test_backtest import figure, hand

S = ValidationStage


# ----------------------------------------------------------------- statistics
def test_the_interval_draws_whole_weeks() -> None:
    rng = np.random.default_rng(3)
    weekly = np.repeat(rng.normal(0.1, 1, 40), 5)  # five identical trades per week
    weeks = [i // 5 for i in range(200)]
    low, high = mean_interval(list(weekly), weeks, 4000, 95) or (0, 0)
    a, b = mean_interval(list(weekly), list(range(200)), 4000, 95) or (0, 0)
    assert low < weekly.mean() < high
    assert (high - low) > 1.8 * (b - a)  # treating them as independent is far too optimistic
    sd = weekly[::5].std() / 40**0.5
    assert (high - low) == pytest.approx(2 * 1.96 * sd, rel=0.1)
    assert mean_interval(list(weekly), weeks, 4000, 95) == (low, high)
    assert mean_interval([1.0] * 7, list(range(7)), 1000, 95) is None


def test_monte_carlo_by_extremes() -> None:
    weeks = list(range(50))
    up = monte_carlo([0.01] * 50, [0.0] * 50, weeks, 1000, 50)
    assert (up.drawdown_95_pct, up.ruin_probability, up.loss_probability) == (0, 0, 0)
    assert up.end_median == pytest.approx(1.01**50)
    down = monte_carlo([-0.05] * 50, [0.0] * 50, weeks, 1000, 50)
    assert (down.ruin_probability, down.loss_probability) == (1, 1)
    # 0-100% higher costs than modelled: an average of half the costs extra.
    dear = monte_carlo([0.0] * 50, [0.01] * 50, weeks, 4000, 50)
    assert dear.loss_probability == pytest.approx(1, abs=0.01)
    assert dear.end_median == pytest.approx(0.995**50, rel=0.02)
    mixed = [0.1, -0.09] * 25
    once = monte_carlo(mixed, [0.0] * 50, weeks, 1000, 50)
    assert once == monte_carlo(mixed, [0.0] * 50, weeks, 1000, 50)
    assert 0 < once.median_drawdown_pct < once.drawdown_95_pct
    assert once.end_low < once.end_median < once.end_high


def test_a_ruined_account_does_not_recover() -> None:
    """One loss of 60% among gains that would make up for it."""
    m = monte_carlo([-0.6, *[0.3] * 9], [0.0] * 10, list(range(10)), 2000, 50)
    assert m.loss_probability >= m.ruin_probability > 0.1
    # The first trade can already be the largest drop: the start is a peak too.
    first = monte_carlo([-0.3] * 8, [0.0] * 8, [0] * 8, 1000, 99)
    assert first.median_drawdown_pct == pytest.approx((1 - 0.7**8) * 100)


def test_overfitting_probability() -> None:
    rng = np.random.default_rng(1)
    luck = [overfit_probability(rng.normal(0, 1, (200, 12)), 10) or 0.0 for _ in range(20)]
    assert 0.35 < np.mean(luck) < 0.75  # the best of random sets is no better afterwards
    skill = rng.normal(0, 1, (200, 12))
    skill[:, 4] += 2
    assert overfit_probability(skill, 10) == 0
    # A set that only shines in one half of the time.
    switch = rng.normal(0, 0.01, (200, 2))
    switch[:100, 0] += 1
    switch[100:, 1] += 1
    assert (overfit_probability(switch, 4) or 0) > 0.3
    assert overfit_probability(np.zeros((200, 3)), 10) is None
    assert overfit_probability(np.ones((200, 1)), 10) is None
    assert overfit_probability(rng.normal(0, 1, (19, 3)), 10) is None


def test_the_sharpe_ratio_is_corrected_for_the_number_of_attempts() -> None:
    r = list(np.random.default_rng(5).normal(0.2, 1, 200))
    few = deflated_sharpe(r, [0.0, 0.1])
    many = deflated_sharpe(r, [0.0, 0.1] * 50)
    assert few is not None and many is not None
    assert 0 < many < few < 1
    same = deflated_sharpe(r, [0.1, 0.1])  # no spread: only the question if it is above 0
    assert same is not None and same > 0.95
    # Bailey and Lopez de Prado (2014), with the numbers filled in by hand.
    x, tried = np.array(r), 10
    sr = x.mean() / x.std(ddof=1)
    z = (x - x.mean()) / x.std()
    others = [0.0, 0.1] * 5
    q = NormalDist().inv_cdf
    luck = float(np.std(others, ddof=1)) * (
        (1 - 0.5772156649) * q(1 - 1 / tried) + 0.5772156649 * q(1 - 1 / (tried * math.e))
    )
    width = (1 - (z**3).mean() * sr + ((z**4).mean() - 1) / 4 * sr**2) ** 0.5
    expected = NormalDist().cdf((sr - luck) * 199**0.5 / width)
    assert deflated_sharpe(r, others) == pytest.approx(expected)
    assert deflated_sharpe(r[:9], [0, 1]) is None
    assert deflated_sharpe([1.0] * 20, [0, 1]) is None
    assert deflated_sharpe(r, [0.1]) is None


# --------------------------------------------------------------- walk-forward
def every(r: float, days: int, step: float = 1, start: datetime = T, **k: Any) -> list[Any]:
    return [
        trade(r + (0.01 if i % 2 else -0.01), start + i * step * DAY, **k)
        for i in range(int(days / step))
    ]


def test_parameters_are_chosen_before_the_test_and_measured_after_it() -> None:
    c = cfg()
    end = T + 210 * DAY
    # "late" becomes brilliant exactly when the first test window starts.
    turn = T + 120 * DAY
    late = every(-0.5, 120) + every(3, 90, start=turn)
    w = walk_forward({"base": every(0.1, 210), "late": late}, "base", T, end, c)
    assert len(w.folds) == 3
    assert [f.test_start for f in w.folds] == [turn + 30 * k * DAY for k in range(3)]
    assert w.folds[0].chosen == "base"
    assert w.folds[0].test.average_r == pytest.approx(0.1, abs=0.02)
    assert sum(f.test.trades for f in w.folds) == w.chosen.trades == 90
    good = walk_forward({"base": every(0.1, 210), "near": every(0.4, 210)}, "base", T, end, c)
    assert {f.chosen for f in good.folds} == {"near"}
    assert good.chosen.average_r == pytest.approx(0.4, abs=0.02)
    assert good.standard.average_r == pytest.approx(0.1, abs=0.02)
    assert good.efficiency == pytest.approx(1, abs=0.02)
    assert good.windows_positive == 1


def test_a_choice_must_also_hold_in_the_validation_period() -> None:
    fades = every(1, 90) + every(-1, 60, start=T + 90 * DAY)
    w = walk_forward({"base": every(0.1, 150), "x": fades}, "base", T, T + 150 * DAY, cfg())
    assert [f.chosen for f in w.folds] == ["base"]


def test_a_result_that_was_not_known_yet_is_not_used() -> None:
    """These gains were made by trades that closed after the training period."""
    slow = [trade(5, T + 80 * DAY + timedelta(hours=k), hours=24 * 15) for k in range(20)]
    later = every(1, 30, start=T + 90 * DAY)  # and it would pass the validation period
    known = {"base": every(0.1, 150), "slow": every(-0.2, 80) + slow + later}
    w = walk_forward(known, "base", T, T + 150 * DAY, cfg())
    assert [f.chosen for f in w.folds] == ["base"]


def test_equal_results_keep_the_standard_parameters_and_windows_are_whole() -> None:
    same = every(0.1, 150)
    better_first = every(0.5, 90) + every(0.1, 60, start=T + 90 * DAY)
    w = walk_forward({"base": same, "x": better_first}, "base", T, T + 150 * DAY, cfg())
    assert [f.chosen for f in w.folds] == ["base"]  # no better in the validation period
    for days, folds in ((149, 0), (150, 1), (179, 1), (180, 2)):
        assert len(walk_forward({"base": same}, "base", T, T + days * DAY, cfg()).folds) == folds
    better_later = every(0.1, 90) + every(0.5, 60, start=T + 90 * DAY)
    tie = walk_forward({"a": better_later, "base": same}, "base", T, T + 150 * DAY, cfg())
    assert [f.chosen for f in tie.folds] == ["base"]


def test_too_few_trades_or_a_tie_keep_the_standard_parameters() -> None:
    few = every(5, 150, step=15)
    w = walk_forward({"base": every(0.1, 150), "few": few}, "base", T, T + 150 * DAY, cfg())
    assert w.folds[0].chosen == "base"
    same = walk_forward(
        {"a": every(0.1, 150), "base": every(0.1, 150)}, "base", T, T + 150 * DAY, cfg()
    )
    assert same.folds[0].chosen == "base"
    none = walk_forward({"base": []}, "base", T, T + 150 * DAY, cfg())
    assert none.folds[0].test == Sample(trades=0)
    assert none.windows_positive is None and none.efficiency is None


def test_adverse_funding_is_charged_for_every_unknown_moment() -> None:
    t = [trade(1, T + k * 7 * DAY, missing_funding=3) for k in range(10)]
    # 3 x 0.01% of 500 USDT = 0.15 USDT, with 10 USDT at risk.
    assert adverse_funding(t, cfg()).average_r == pytest.approx(1 - 0.015)
    assert adverse_funding(every(1, 10), cfg()).average_r == pytest.approx(1)


def test_received_funding_does_not_make_costs_smaller() -> None:
    paid = [trade(1, T + k * 7 * DAY, gross_pnl=D(12), fees=D(2)) for k in range(10)]
    extra: dict[str, Any] = {"gross_pnl": D(9), "fees": D(2), "funding": D(-3)}
    received = [trade(1, T + k * 7 * DAY, **extra) for k in range(10)]
    assert shuffled(received, cfg()) == shuffled(paid, cfg())


# ------------------------------------------------------------------- verdicts
@lru_cache
def good() -> StrategyStudy:
    """A strategy that deserves to pass, on made-up trades."""
    n, days = 300, 900
    rs = [1.5 if k % 5 < 3 else -1.0 for k in range(n)]
    regimes = ("BULL_TREND", "BEAR_TREND")

    def trades(shift: float) -> list[BacktestTrade]:
        return [
            trade(r + shift + (k % 7) / 100, T + 3 * k * DAY, regime=regimes[k // 4 % 2])
            for k, r in enumerate(rs)
        ]

    sim = hand([])
    sim.trades = trades(0)
    sim.end = T + days * DAY
    sim.equity = []
    sim.ending_balance = 2000 + sum((x.net_pnl for x in sim.trades), start=trade(0).net_pnl)
    sim.max_drawdown_pct = 12
    sim.equity = [EquityPoint(day=sim.end.date(), equity=sim.ending_balance, drawdown_pct=0)]
    base = figure(sim, cfg())
    return study(
        identity=("trend", "0.1.0", "hash"),
        signals=n,
        trades={"trend": trades(0), "trend a=1": trades(0.02), "trend a=2": trades(-0.05)},
        slot="trend",
        standard=base,
        costs={"costs x1.5": base, "costs x2.0": base},
        limit_entry=base,
        cfg=cfg(),
    )


def verdicts(s: StrategyStudy) -> dict[ValidationStage, StageVerdict]:
    return {v.stage: v for v in judge(s, cfg())}


def test_a_good_strategy_passes_what_history_can_answer() -> None:
    v = {k: x.outcome for k, x in verdicts(good()).items()}
    assert v.pop(S.OUT_OF_SAMPLE) is Outcome.NOT_RUN
    assert v.pop(S.PAPER_TRADING) is Outcome.NOT_RUN
    assert set(v.values()) == {Outcome.PASS}, verdicts(good())
    assert len(v) == 6
    assert ready_for_holdout(good()) == []


def _set(name: str, **over: Any) -> dict[str, Any]:
    return {name: getattr(good(), name).model_copy(update=over)}


@pytest.mark.parametrize(
    ("stage", "change", "why"),
    [
        (S.BACKTEST, lambda: _set("standard", expectancy_r=-0.1), "not positive"),
        (S.BACKTEST, lambda: _set("standard", expectancy_low=-0.01), "may be chance"),
        (S.BACKTEST, lambda: _set("standard", expectancy_low=None), "may be chance"),
        (S.BACKTEST, lambda: _set("standard", net_pnl=-1), "net loss"),
        (S.BACKTEST, lambda: _set("standard", profit_factor=1.0), "profit factor"),
        (S.BACKTEST, lambda: _set("standard", max_drawdown_pct=30.1), "drawdown"),
        (S.WALK_FORWARD, lambda: _set("walk_forward", chosen=Sample(trades=9, average_r=0.1,
         low=-0.1, high=0.3)), "may be chance"),
        (S.WALK_FORWARD, lambda: _set("walk_forward", standard=Sample(trades=9, average_r=-0.1)),
         "standard parameters lose"),
        (S.WALK_FORWARD, lambda: _set("walk_forward", windows_positive=0.54), "test windows"),
        (S.WALK_FORWARD, lambda: _set("walk_forward", windows_positive=None), "test windows"),
        (S.WALK_FORWARD, lambda: {"overfit_probability": 0.5}, "overfitting"),
        (S.WALK_FORWARD, lambda: {"overfit_probability": None}, "overfitting unknown"),
        (S.WALK_FORWARD, lambda: {"variants": {
            "a": Sample(trades=9, average_r=-0.1), "b": Sample(trades=9, average_r=0.1)}},
         "neighbouring"),
        (S.WALK_FORWARD, lambda: {"variants": {}}, "neighbouring"),
        (S.COST_SENSITIVITY, lambda: {"costs": {
            **good().costs, "costs x1.5": good().standard.model_copy(update={"expectancy_r": 0})}},
         "costs x1.5"),
        (S.COST_SENSITIVITY, lambda: {"adverse_funding": Sample(trades=9, average_r=-0.01)},
         "adverse funding"),
        (S.MONTE_CARLO, lambda: _set("monte_carlo", drawdown_95_pct=40.1), "drawdown"),
        (S.MONTE_CARLO, lambda: _set("monte_carlo", ruin_probability=0.011), "losing 50"),
        (S.MONTE_CARLO, lambda: _set("monte_carlo", loss_probability=0.051), "ending with a loss"),
        (S.REGIME_ANALYSIS, lambda: {"regimes": {
            "A": Sample(trades=30, average_r=0.2), "B": Sample(trades=30, average_r=-0.1)}},
         "only 1 regimes"),
        (S.REGIME_ANALYSIS, lambda: {"regimes": {
            "A": Sample(trades=30, average_r=0.2), "B": Sample(trades=30, average_r=0.1),
            "C": Sample(trades=30, average_r=-0.5, low=-0.9, high=-0.1)}}, "loses in C"),
    ],
)  # fmt: skip
def test_every_limit_can_fail_a_stage(stage: ValidationStage, change: Any, why: str) -> None:
    bad = good().model_copy(update=change())
    v = verdicts(bad)
    assert v[stage].outcome is Outcome.FAIL
    assert why in v[stage].reason
    assert [k for k, x in v.items() if x.outcome is Outcome.FAIL] == [stage]
    judged = bad.model_copy(update={"verdicts": tuple(v.values())})
    assert ready_for_holdout(judged) == [f"{stage.value}: FAIL"]


def test_too_few_trades_is_neither_good_nor_bad() -> None:
    s = good().standard
    v = verdicts(good().model_copy(update={"standard": s.model_copy(update={"total_trades": 99})}))
    assert {x.outcome for x in v.values()} == {Outcome.INCONCLUSIVE, Outcome.NOT_RUN}
    closed = ready_for_holdout(good().model_copy(update={"verdicts": tuple(v.values())}))
    assert len(closed) == 6
    enough = verdicts(
        good().model_copy(update={"standard": s.model_copy(update={"total_trades": 100})})
    )
    assert enough[S.SAMPLE_SIZE].outcome is Outcome.PASS
    one = verdicts(good().model_copy(update={"regimes": {
        "A": Sample(trades=200, average_r=0.2),
        "B": Sample(trades=29, average_r=-2, high=-1)}}))  # fmt: skip
    assert one[S.REGIME_ANALYSIS].outcome is Outcome.INCONCLUSIVE
    empty = judge_holdout(s.model_copy(update={"total_trades": 29}), cfg().validation)
    assert empty.outcome is Outcome.INCONCLUSIVE


def test_the_verdict_of_the_final_test() -> None:
    s, v = good().standard, cfg().validation
    assert judge_holdout(s, v).outcome is Outcome.PASS
    assert judge_holdout(s.model_copy(update={"expectancy_r": 0}), v).outcome is Outcome.FAIL
    assert judge_holdout(s.model_copy(update={"max_drawdown_pct": 31}), v).outcome is Outcome.FAIL


def test_the_limits_cannot_be_made_meaningless() -> None:
    raw = cfg().validation.model_dump()
    for bad in (
        {"min_profit_factor": "0.9"},
        {"cost_multipliers": ("1", "2")},
        {"cost_multipliers": ("2", "1.5")},
        {"overfit_blocks": 7},
        {"max_overfit_probability": "0.6"},
        {"min_holdout_trades": 5},
        {"min_regimes": 1},
    ):
        with pytest.raises(ValueError):
            ValidationConfig.model_validate({**raw, **bad})
    assert isinstance(good().monte_carlo, MonteCarloSummary)
    assert sample([], cfg().validation) == Sample(trades=0)


# -------------------------------------------------------- a complete, small run
BTC = "BTCUSDT"
FIRST = datetime(2026, 3, 2, tzinfo=UTC)


@lru_cache
def small() -> AppConfig:
    return cfg(
        backtest={
            "training_days": 3,
            "validation_days": 1,
            "out_of_sample_days": 1,
            "holdout_days": 30,
            "context_days": 45,
            "part_days": 3,
            "instrument_days": 7,
        },
        validation={"bootstrap_samples": 1000, "monte_carlo_runs": 1000},
    )


@pytest.fixture(scope="module")
def db(tmp_path_factory: pytest.TempPathFactory) -> str:
    """BTC in long waves, 51 days before the final test period and 30 days in it."""
    path = str(tmp_path_factory.mktemp("bt") / "h.sqlite")
    rng = np.random.default_rng(4)
    rows = wave(81 * 288, 60000, 1500, 288 * 5)
    noise = rng.normal(0, 25, len(rows) + 1)
    bars = []
    for i, (o, _, _, c, _) in enumerate(rows):
        a, b = round(o + noise[i], 1), round(c + noise[i + 1], 1)
        top, bottom = round(max(a, b) + 20, 1), round(min(a, b) - 20, 1)
        bars.append(candle(i, a, top, bottom, b, f"{50 + i % 9}.001", start=FIRST))
    conn = connect(path)
    repo = MarketRepository(conn)
    repo.upsert_candles(bars)
    end = bars[-1].close_time
    for tf in (Timeframe.M15, Timeframe.M30, Timeframe.H1, Timeframe.H4):
        repo.upsert_candles(resample(bars, tf, end, end))
    conn.close()
    return path


START, END = FIRST + 45 * DAY, FIRST + 81 * DAY


@pytest.fixture(scope="module")
def done(db: str) -> studies.Outcome:
    return run_study(db, small(), [BTC], START, END, neighbours=False, jobs=1)


def test_a_complete_run(done: studies.Outcome, db: str) -> None:
    run, journals, curves = done
    assert (run.period_start, run.period_end, run.data_end) == (START, END - 30 * DAY, END)
    assert run.evaluations == 6 * 288
    assert run.errors == {}
    assert [s.strategy_id for s in run.strategies] == [c.id for c in STRATEGIES]
    assert set(journals) == set(curves) == {*(c.id for c in STRATEGIES), "portfolio"}
    assert len(run.strategies[0].walk_forward.folds) == 2
    assert run.coverage[BTC].missing_bars == 0
    assert run.coverage[BTC].last < run.period_end
    assert any("only" in x for x in run.limitations)  # far less than 365 days
    assert any("committee" in x for x in run.limitations)
    assert any("order book" in x for x in run.limitations)
    for s in run.strategies:
        assert all(v.outcome in (Outcome.INCONCLUSIVE, Outcome.NOT_RUN) for v in s.verdicts)
        assert s.standard.config_fingerprint == run.portfolio.config_fingerprint
        assert s.costs["costs x1.5"].config_fingerprint != s.standard.config_fingerprint


def test_every_figure_comes_from_its_own_account(db: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Which signals, costs and order type each account gets, and where its result ends up."""
    c, ids = small(), [cls.id for cls in STRATEGIES]
    near = [k for k in slots(c) if " " in k]
    found = {k: [idea(at=START + n * DAY / 100)] for n, k in enumerate([*ids, *near])}
    monkeypatch.setattr(studies, "find_signals", lambda *a, **k: Found(found))
    jobs: dict[str, studies.Job] = {}

    def accounts(_: str, wanted: Any, *__: Any) -> dict[str, Any]:
        jobs.update(wanted)
        # Every account gets a result that only it has.
        sims = {k: hand([1 + n / 100]) for n, k in enumerate(wanted)}
        for x in sims.values():
            x.start, x.end = START, END - 30 * DAY
        return sims

    monkeypatch.setattr(studies, "_simulate_all", accounts)
    run, _, _ = run_study(db, c, [BTC], START, END)
    mine = {k: 1 + n / 100 for n, k in enumerate(jobs)}
    others = ("limit", "costs x1.5", "costs x2.0")
    assert set(jobs) == {*found, "portfolio", *(f"{k} {x}" for k in ids for x in others)}
    assert jobs["portfolio"].ideas == tuple(found[k][0] for k in ids)  # no neighbours
    for k in near:
        assert jobs[k].ideas == tuple(found[k]) and jobs[k].cfg == c
    # A stop that moves follows the line of the standard version, in a neighbour that of its own
    # setting. Accounts of other strategies get the line too and have nothing to use it for.
    every = slots(c)
    for k, job in jobs.items():
        slot = k if k in every and k.startswith("chandelier ") else "chandelier"
        (name, line), *more = job.exits.items()
        assert (name, more) == ("chandelier", [])
        assert line.parameter_hash() == every[slot].parameter_hash(), k
    assert len({j.exits["chandelier"].parameter_hash() for j in jobs.values()}) > 5
    for st in run.strategies:
        k = st.strategy_id
        own = jobs[k].exits
        assert jobs[k] == studies.Job(tuple(found[k]), c, (BTC,), START, END - 30 * DAY, exits=own)
        assert jobs[f"{k} limit"].order_type is OrderType.LIMIT
        assert jobs[f"{k} costs x2.0"].cfg == studies.dearer(c, D(2))
        assert jobs[f"{k} costs x1.5"].cfg == studies.dearer(c, D("1.5"))
        for name in others:
            assert jobs[f"{k} {name}"].ideas == tuple(found[k])
        assert st.standard.expectancy_r == pytest.approx(mine[k])
        assert st.limit_entry.expectancy_r == pytest.approx(mine[f"{k} limit"])
        for name, r in st.costs.items():
            assert r.expectancy_r == pytest.approx(mine[f"{k} {name}"])
        assert {x: v.average_r for x, v in st.variants.items()} == pytest.approx(
            {x: mine[x] for x in near if x.startswith(k + " ")}
        )
    assert run.portfolio.expectancy_r == pytest.approx(mine["portfolio"])


def test_the_result_does_not_depend_on_the_number_of_processes(
    done: studies.Outcome, db: str
) -> None:
    assert run_study(db, small(), [BTC], START, END, neighbours=False, jobs=3) == done


def test_the_final_test_period_is_not_read(done: studies.Outcome, db: str, tmp_path: Path) -> None:
    """Ruin every candle of it: neither the result nor its identity may change."""
    copy = str(tmp_path / "copy.sqlite")
    a, b = sqlite3.connect(db), sqlite3.connect(copy)
    a.backup(b)
    b.execute(
        "UPDATE candles SET close=open, high='99999999', low='1' WHERE open_time_ms>=?",
        (int(done[0].period_end.timestamp() * 1000),),
    )
    b.commit()
    a.close()
    b.close()
    assert run_study(copy, small(), [BTC], START, END, neighbours=False, jobs=1) == done


def test_no_decision_uses_later_candles(db: str) -> None:
    r = leakage(db, small(), [BTC], START, START + 3 * DAY, 4)
    assert r["decisions_changed"] == []
    assert r["trades_changed"] is False
    assert r["moments_checked"] == 4 or r["with_a_signal"] == 0


def test_the_leakage_check_can_fail(db: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A strategy that looks at how the day ends must be found out."""
    from btcbot.backtest import signals
    from tests.test_backtest import Loud

    class Seldom(Loud):
        """Twice a day is enough here."""

        def evaluate(self, ctx: Any) -> Any:
            x = super().evaluate(ctx)
            if ctx.as_of.hour % 12 or ctx.as_of.minute:
                return x.model_copy(update={"action": SignalAction.NO_TRADE})
            return x

    class Peeks(Seldom):
        def evaluate(self, ctx: Any) -> Any:
            everything = ctx.frames[self.tf_entry]._a.bars.close
            return super().evaluate(ctx).model_copy(update={"evidence": (f"{everything[-1]}",)})

    def use(s: type[Loud]) -> None:
        for m in (signals, studies):
            monkeypatch.setattr(m, "slots", lambda c, n, only=None: {"trend": s(c)})

    use(Peeks)
    r = leakage(db, small(), [BTC], START, START + DAY, 4)
    assert r["passed"] is False
    assert r["decisions_changed"]
    use(Seldom)
    honest = leakage(db, small(), [BTC], START, START + DAY, 4)
    assert honest["decisions_changed"] == []
    assert honest["errors"] == {}


def test_too_little_data_is_refused(db: str) -> None:
    with pytest.raises(StudyError, match="too short"):
        run_study(db, small(), [BTC], END - 32 * DAY, END)
    with pytest.raises(StudyError, match="no stored ETHUSDT"):
        run_study(db, small(), ["ETHUSDT"], START, END)


# ------------------------------------------------------------- final test
@pytest.fixture
def conn(tmp_path: Path, db: str) -> Iterator[sqlite3.Connection]:
    path = str(tmp_path / "own.sqlite")
    a, b = sqlite3.connect(db), sqlite3.connect(path)
    a.backup(b)
    a.close()
    b.close()
    c = connect(path)
    yield c
    c.close()


def path_of(c: sqlite3.Connection) -> str:
    return str(c.execute("PRAGMA database_list").fetchone()[2])


def passing(run: BacktestRun) -> BacktestRun:
    """As if every earlier stage had passed. Only for testing the lock."""

    def ok(s: StrategyStudy) -> StrategyStudy:
        later = (S.OUT_OF_SAMPLE, S.PAPER_TRADING)
        done_ = tuple(
            v if v.stage in later else v.model_copy(update={"outcome": Outcome.PASS})
            for v in s.verdicts
        )
        return s.model_copy(update={"verdicts": done_})

    return run.model_copy(update={"strategies": tuple(ok(s) for s in run.strategies)})


def test_the_final_test_stays_closed_and_opens_once(
    done: studies.Outcome, conn: sqlite3.Connection
) -> None:
    run, journals, curves = done
    repo, db = BacktestRepository(conn), path_of(conn)
    b = small().backtest.model_copy(update={"part_days": 10})  # larger parts: less repeated work
    quick = small().model_copy(update={"backtest": b})
    now = datetime(2026, 12, 22, tzinfo=UTC)
    with pytest.raises(StudyError, match="stays closed: SAMPLE_SIZE: INCONCLUSIVE"):
        final_test(db, small(), run, "trend", now)
    assert conn.execute("SELECT count(*) FROM holdout_uses").fetchone()[0] == 0
    ready = passing(run)
    repo.save_run(ready, journals, curves, now)
    other = small().model_copy(update={"costs": FREE.costs})
    with pytest.raises(StudyError, match="settings have changed"):
        final_test(db, other, ready, "trend", now)
    use, trades = final_test(db, quick, ready, "trend", now, jobs=3)
    assert (use.period_start, use.period_end) == (run.period_end, run.data_end)
    assert use.result.total_trades == len(trades)
    assert all(run.period_end <= t.signal_at < run.data_end for t in trades)
    assert use.verdict.stage is S.OUT_OF_SAMPLE
    assert use.earlier_uses == 0
    assert repo.holdout("trend", use.strategy_version, use.parameter_hash) == use
    with pytest.raises(HoldoutUsedError):
        final_test(db, small(), ready, "trend", now)


def test_a_look_counts_even_if_the_calculation_breaks(
    done: studies.Outcome, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready, now = passing(done[0]), datetime(2026, 12, 22, tzinfo=UTC)
    BacktestRepository(conn).save_run(ready, done[1], done[2], now)

    def broken(*_: Any, **__: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(studies, "find_signals", broken)
    with pytest.raises(KeyboardInterrupt):
        final_test(path_of(conn), small(), ready, "trend", now)
    with pytest.raises(HoldoutUsedError):
        final_test(path_of(conn), small(), ready, "trend", now)
    # Another strategy may still look, and it is known that somebody looked before.
    s = next(x for x in ready.strategies if x.strategy_id == "sweep")
    key = (s.strategy_id, s.strategy_version, s.parameter_hash)
    a, b = ready.period_end, ready.data_end
    assert BacktestRepository(conn).start_holdout(ready.run_id, key, a, b, now) == 1


# ------------------------------------------------------------------- storage
def test_a_run_is_stored_once_and_never_changed(
    done: studies.Outcome, conn: sqlite3.Connection
) -> None:
    run, journals, curves = done
    repo, now = BacktestRepository(conn), datetime(2026, 12, 22, tzinfo=UTC)
    assert repo.save_run(run, journals, curves, now) is True
    assert repo.save_run(run, journals, curves, now + DAY) is False
    assert repo.run(run.run_id) == run
    assert repo.run_ids() == [(run.run_id, now)]
    assert all(repo.journal(run.run_id, k) == list(v) for k, v in journals.items())
    assert all(repo.curve(run.run_id, k) == list(v) for k, v in curves.items())
    with pytest.raises(NotReproducibleError):
        repo.save_run(run.model_copy(update={"evaluations": 1}), journals, curves, now)
    with pytest.raises(NotReproducibleError):
        repo.save_run(run, {**journals, "trend": [trade(1)]}, curves, now)
    with pytest.raises(ValueError):
        repo.save_run(run, {}, curves, now)
    for sql in ("UPDATE backtest_runs SET payload=''", "DELETE FROM backtest_runs"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(sql)


def test_uses_of_the_final_test_cannot_be_erased(
    done: studies.Outcome, conn: sqlite3.Connection
) -> None:
    run, now = done[0], datetime(2026, 12, 22, tzinfo=UTC)
    repo = BacktestRepository(conn)
    repo.save_run(run, {"trend": [trade(1)]}, {"trend": hand([1]).equity}, now)
    repo.start_holdout(run.run_id, ("trend", "0.1.0", "h"), T, T + DAY, now)
    conn.execute("INSERT INTO holdout_results VALUES ('trend','0.1.0','h','{}')")
    for table in ("holdout_uses", "holdout_results", "backtest_trades", "backtest_equity"):
        name = "strategy_id" if table.startswith("holdout") else "account"
        for sql in (f"UPDATE {table} SET {name}='x'", f"DELETE FROM {table}"):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(sql)
    # A period that does not overlap is not an earlier look.
    assert repo.start_holdout(run.run_id, ("a", "1", "h"), T + DAY, T + 2 * DAY, now) == 0
    assert repo.start_holdout(run.run_id, ("b", "1", "h"), T, T + 2 * DAY, now) == 2


# --------------------------------------------------------- report and commands
def test_the_report_shows_everything_and_loads_nothing(
    done: studies.Outcome, tmp_path: Path
) -> None:
    run, _, curves = done
    evil = good().model_copy(
        update={
            "standard": good().standard.model_copy(
                update={"refusals": {"<script>alert(1)</script>": 3}}
            )
        }
    )
    page = html(run.model_copy(update={"strategies": (evil,)}), curves)
    assert "<script>alert" not in page
    assert "&lt;script&gt;alert" in page
    for text in ("http://", "https://", "src=", "nan", "None"):
        assert text not in page, text
    for text in ("Equity and drawdown", "Costs in USDT", "Average R per market regime",
                 "Walk-forward", "Monte Carlo", "Neighbouring parameters", "Limitations",
                 "Final test period", "Paper trading only", "Sortino", "Calmar"):  # fmt: skip
        assert text in page, text
    assert page.count("class=line") == 2 * 2  # equity and drawdown, of one strategy and all

    # Every line of an axis has its own number, also when the drawdown is tiny.
    tiny = [p.model_copy(update={"drawdown_pct": 1.5}) for p in curves["trend"][:1]] or [
        EquityPoint(day=run.period_start.date(), equity=D(2000), drawdown_pct=1.5)
    ]
    only = run.model_copy(update={"strategies": (evil,)})
    small_page = html(only, {**curves, "trend": tiny})
    chart = small_page.split('data-unit="%"')[1].split("</svg>")[0]
    labels = re.findall(r"text-anchor=end>([^<]*%)<", chart)
    assert labels and len(set(labels)) == len(labels) and "-0%" not in labels

    rows = {"trend": [trade(1), trade(-1, T + DAY)], "portfolio": [trade(2)]}
    a, b = write_csv(tmp_path, "r", rows, {"trend": hand([1]).equity})
    with a.open() as f:
        lines = list(csv.DictReader(f))
    assert [x["account"] for x in lines] == ["trend", "trend", "portfolio"]
    assert float(lines[1]["net_r"]) == -1
    assert set(BacktestTrade.model_fields) < set(lines[0])
    assert b.read_text().splitlines()[0] == "account,day,equity,drawdown_pct"


def test_commands(
    conn: sqlite3.Connection,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Loaded:
        config = small()

    monkeypatch.setattr(cli, "load_config", lambda: Loaded)
    monkeypatch.setattr(studies, "slots", lambda c, n, only=None: slots_(c, False))
    monkeypatch.setattr("btcbot.backtest.signals.slots", lambda c, n, only=None: slots_(c, False))
    base = ["--db", path_of(conn), "--jobs", "2"]
    period = ["--symbols", BTC, "--start", START.isoformat(), "--end", END.isoformat()]

    def call(*a: str) -> Any:
        code = cli.main([*base, *a])
        return code, json.loads(capsys.readouterr().out)

    assert call("audit", *period)[1][BTC]["missing_bars"] == 0
    out, cache = str(tmp_path / "rep"), str(tmp_path / "cache")
    code, first = call("run", *period, "--out", out, "--cache", cache)
    assert code == 0 and first["stored"] == "new"
    assert all(Path(f).stat().st_size > 0 for f in first["files"])
    _, again = call("run", *period, "--out", out, "--cache", cache)
    assert again["stored"] == "identical to the stored run"
    assert call("report", "--out", out)[1]["files"] == first["files"]
    with pytest.raises(SystemExit, match="stays closed"):
        cli.main([*base, "holdout", "trend"])
    recorded = call("record")[1]
    assert set(recorded.values()) == {"nothing to record"}  # too few trades prove nothing
    with pytest.raises(SystemExit, match="no such run"):
        cli.main([*base, "report", "--run", "x"])
    with pytest.raises(SystemExit, match="jobs"):
        cli.main(["--db", ":memory:", "--jobs", "0", "report"])


def test_a_failed_stage_rejects_the_version_and_a_pass_approves_nothing(
    done: studies.Outcome, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Loaded:
        config = small()

    monkeypatch.setattr(cli, "load_config", lambda: Loaded)
    run = passing(done[0])
    a, b, *rest = run.strategies
    failed = tuple(
        v.model_copy(update={"outcome": Outcome.FAIL}) if v.stage is S.MONTE_CARLO else v
        for v in a.verdicts
    )
    run = run.model_copy(
        update={"strategies": (a.model_copy(update={"verdicts": failed}), b, *rest)}
    )
    store, shipped = StrategyRepository(conn), load_config().config
    registry = Registry(store)
    got = record(BacktestRepository(conn), store, run, shipped)
    assert got[f"{a.strategy_id} {a.strategy_version}"] == "REJECTED"
    assert got[f"{b.strategy_id} {b.strategy_version}"] == "IN_VALIDATION"
    v = registry.get(a.strategy_id, a.strategy_version)
    assert v is not None
    assert {r.stage for r in v.stage_results} == {
        S.SAMPLE_SIZE, S.BACKTEST, S.WALK_FORWARD, S.COST_SENSITIVITY, S.MONTE_CARLO,
        S.REGIME_ANALYSIS}  # fmt: skip
    # The same evidence again changes nothing.
    count = "SELECT count(*) FROM validation_runs"
    before = conn.execute(count).fetchone()[0]
    assert set(record(BacktestRepository(conn), store, run, shipped).values()) == {
        "nothing to record"
    }
    assert conn.execute(count).fetchone()[0] == before == 6 * len(STRATEGIES)


def slots_(c: AppConfig, _: bool) -> dict[str, Any]:
    from btcbot.backtest.signals import NOT_IN_HISTORY

    return {cls.id: cls(c, NOT_IN_HISTORY) for cls in STRATEGIES}
