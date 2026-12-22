"""Phase 8: fills in R, ledgers, leaderboard, ablation, governance, storage, desk, CLI, API."""

from __future__ import annotations

import ast
import io
import itertools
import json
import sqlite3
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import btcbot.tournament
from btcbot.api.app import create_app
from btcbot.config import load_config
from btcbot.contracts.analysis import RegimeLabel
from btcbot.contracts.common import SignalAction, Timeframe
from btcbot.contracts.research import StrategyStatus, ValidationStage
from btcbot.contracts.tournament import (
    SIGNAL_REPLAY,
    AblationVerdict,
    ExitKind,
    SignalTrade,
    ValidationRun,
)
from btcbot.contracts.trading import StrategySignal
from btcbot.quant.series import Bars
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.strategy_repo import NotReproducibleError, StrategyRepository
from btcbot.strategies.base import Module, Strategy
from btcbot.strategies.breakout import Breakout
from btcbot.strategies.catalog import STRATEGIES
from btcbot.strategies.context import StrategyContext
from btcbot.tournament import __main__ as cli
from btcbot.tournament import desk
from btcbot.tournament.fills import CostModel, follow
from btcbot.tournament.governance import GovernanceError, Registry
from btcbot.tournament.performance import compare, performance, ranking
from btcbot.tournament.replay import (
    ABLATIONS,
    Ledger,
    replay_symbol,
    run_id,
    summarise,
    variants,
)
from tests.committee_helpers import signal
from tests.quant_helpers import START
from tests.strategy_helpers import SYM, Bar, breakout_long, btc_view, candles, cfg, history, mirror

T = START
FEE, SLIP = Decimal("0.00055"), Decimal("0.0002")
FREE = cfg(costs={"taker_fee_pct": 0, "maker_fee_pct": 0, "base_slippage_bps": 0})
Row = tuple[float, float, float, float]
#: Up to and just through TP1 (103) without touching the entry again.
TO_TP1: tuple[Row, Row] = ((100, 102, 99.5, 101.5), (101.5, 103.1, 101, 103))


def sig(
    action: str = "LONG", entry: str = "100", stop: str | None = None, **over: Any
) -> StrategySignal:
    long = action == "LONG"
    e, s = Decimal(entry), Decimal(stop or ("98" if long else "102"))
    r = (e - s) if long else (s - e)
    d = 1 if long else -1
    return signal(
        action,
        **{
            "symbol": SYM,
            "as_of": T,
            "entry_price": e,
            "stop_loss": s,
            "take_profits": tuple(
                e + d * r * m for m in (Decimal("1.5"), Decimal("2.5"), Decimal("3.5"))
            ),
            "risk": {**signal().model_dump()["risk"], "stop_distance": r},
            **over,
        },
    )


def bars(*rows: Row, flip: bool = False) -> Bars:
    data: list[Bar] = [(*r, 10) for r in rows]
    return Bars.from_candles(candles(mirror(data, 100) if flip else data))


def go(s: StrategySignal, b: Bars, c: Any = FREE, **kw: Any) -> SignalTrade | str:
    return follow(s, b, kw.pop("end", b.close_time(len(b) - 1)), c, kw.pop("funding", {}))


def trade(s: StrategySignal, b: Bars, c: Any = FREE, **kw: Any) -> SignalTrade:
    x = go(s, b, c, **kw)
    assert isinstance(x, SignalTrade), x
    return x


# ------------------------------------------------------------ fills, LONG and SHORT
@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize(
    ("rows", "kinds", "net"),
    [
        # stop: exactly -1R
        ([(100, 101, 99, 100), (100, 100, 97.5, 98)], ["STOP"], "-1"),
        # stop and first target in one bar: the stop counts
        ([(100, 104, 98, 103)], ["STOP"], "-1"),
        # a gap over the stop is filled at the open
        ([(100, 101, 99, 100), (97, 98, 96, 97)], ["STOP"], "-1.5"),
        # all three targets, one per bar: 0.4x1.5 + 0.3x2.5 + 0.3x3.5
        (
            [*TO_TP1, (103.5, 105.1, 103.4, 105), (105, 107.1, 104, 107)],
            ["TP1", "TP2", "TP3"],
            "2.4",
        ),
        # a bar that only touches the target does not fill it
        ([(100, 103, 99, 100), (100, 100, 97, 98)], ["STOP"], "-1"),
        # after TP1 the rest stops at breakeven
        ([*TO_TP1, (103, 104, 99, 100)], ["TP1", "STOP"], "0.6"),
        # the same within one bar: pessimistic
        ([(100, 103.1, 99.5, 103)], ["TP1", "STOP"], "0.6"),
        # after TP2 the rest stops at TP1
        (
            [*TO_TP1, (103.5, 105.1, 103.4, 105), (105, 106, 102.9, 103)],
            ["TP1", "TP2", "STOP"],
            "1.8",
        ),
        # one bar through everything without coming back: impossible to know, so not assumed
        ([(100, 108, 100, 107)], ["TP1", "STOP"], "0.6"),
    ],
)
def test_path_of_a_trade(flip: bool, rows: list[Row], kinds: list[str], net: str) -> None:
    x = trade(sig("SHORT" if flip else "LONG"), bars(*rows, flip=flip))
    assert [e.kind.value for e in x.exits] == kinds
    assert x.net_r == Decimal(net)
    assert x.closed_at == T + len(rows) * timedelta(minutes=5)
    assert x.opened_at == T


def test_costs_are_charged_on_every_fill() -> None:
    x = trade(sig(), bars((100, 101, 99, 100), (100, 100, 97.5, 98)), cfg())
    fill = 100 * (1 + SLIP)
    got = 98 * (1 - SLIP)
    unit = fill - 98
    assert x.fill_price == fill
    assert float(x.net_r) == pytest.approx(float((got - fill - FEE * (fill + got)) / unit))
    assert float(x.fees_r) == pytest.approx(float(FEE * (fill + got) / unit))
    assert float(x.slippage_r) == pytest.approx(float((100 * SLIP + 98 * SLIP) / unit))
    assert float(x.gross_r) == pytest.approx(float(-2 / unit))


def test_breakeven_pays_the_fees() -> None:
    c = cfg(costs={"base_slippage_bps": 0})
    x = trade(sig(), bars(*TO_TP1, (103, 104, 99, 100)), c)
    assert x.exits[1].price == 100 * (1 + 2 * FEE)
    rest = x.net_r - Decimal("0.4") * (Decimal("1.5") - FEE * (100 + 103) / 2)
    assert abs(rest) < Decimal("0.0001")  # the remaining 60% ends at zero


def test_all_strategies_pay_the_same_costs() -> None:
    b = bars((100, 101, 99, 100), (100, 100, 97.5, 98))
    out = {trade(sig(strategy=cls.id), b, cfg()).net_r for cls in STRATEGIES}
    assert len(out) == 1
    assert CostModel.of(cfg()) == CostModel(FEE, SLIP)


@pytest.mark.parametrize("flip", [False, True])
def test_the_planned_entry_can_be_missed(flip: bool) -> None:
    s = sig("SHORT" if flip else "LONG")
    late = bars((100.51, 103, 100, 102), flip=flip)
    assert go(s, late) == "entry missed"
    assert isinstance(go(s, bars((100.5, 101, 100, 101), flip=flip)), SignalTrade)
    assert go(s, bars((97, 99, 96, 98), flip=flip)) == "opened beyond the stop"
    assert go(replace_time(s, 5), bars((100, 101, 99, 100), flip=flip)) == "no bar after the signal"


def replace_time(s: StrategySignal, minutes: int) -> StrategySignal:
    return s.model_copy(update={"as_of": s.as_of + timedelta(minutes=minutes)})


def test_a_trade_at_the_end_of_the_data_stays_open() -> None:
    b = bars(*TO_TP1, (103, 104, 102, 103))
    x = trade(sig(), b)
    assert x.closed_at is None
    assert [e.kind for e in x.exits] == [ExitKind.TP1]
    # The end limits what is seen, also when more bars exist.
    first = trade(
        sig(), bars((100, 101, 99, 100), (100, 100, 97, 98)), end=T + timedelta(minutes=5)
    )
    assert first.closed_at is None


def test_missing_candles_make_the_result_unknown() -> None:
    c5 = candles([(100, 101, 99, 100, 1)] * 4)
    del c5[2]
    assert go(sig(), Bars.from_candles(c5)) == "missing candles during the trade"


@pytest.mark.parametrize(("flip", "expected"), [(False, "0.05"), (True, "-0.05")])
def test_funding_is_paid_or_received_and_never_invented(flip: bool, expected: str) -> None:
    n = 8 * 12 + 2
    b = bars(*[(100, 101, 99, 100)] * n, flip=flip)
    at = T + timedelta(hours=8)
    s = sig("SHORT" if flip else "LONG")
    x = trade(s, b, funding={at: Decimal("0.001"), T: Decimal(9)})  # opened at T: not held before
    assert x.funding_r == Decimal(expected)
    assert x.net_r == -Decimal(expected)
    assert x.missing_funding == 0
    y = trade(s, b)
    assert y.funding_r == 0
    assert y.missing_funding == 1


def test_the_journal_entry_must_add_up() -> None:
    x = trade(sig(), bars((100, 101, 97, 98)), cfg()).model_dump()
    SignalTrade.model_validate(x)
    for bad in (
        {"net_r": Decimal(1)},
        {"closed_at": None},
        {"exits": ()},
        {"opened_at": T - timedelta(minutes=5)},
        {"initial_stop": Decimal(101)},
    ):
        with pytest.raises(ValidationError):
            SignalTrade.model_validate({**x, **bad})


# ----------------------------------------------------------------- performance
def result(net: float, day: int = 0, **over: Any) -> SignalTrade:
    """A closed trade with this net result."""
    base = trade(sig(), bars((100, 101, 97, 98)))
    t = T + timedelta(days=day)
    r = Decimal(str(net))
    return base.model_copy(
        update={
            "net_r": r,
            "gross_r": r,
            "closed_at": t + timedelta(minutes=5),
            "opened_at": t,
            "signal_at": t,
            **over,
        }
    )


TC = cfg().tournament
END = T + timedelta(days=60)


def perf(rs: Sequence[float], need: int = 1, days: int = 60, gap: int = 1) -> Any:
    trades = [result(r, i * gap) for i, r in enumerate(rs)]
    return performance(trades, TC, T, T + timedelta(days=days), need)


def test_performance_figures() -> None:
    p = perf([1, -1, 2, -1, -1, 3], gap=8)
    assert (p.trades, p.net_r, p.win_rate) == (6, 3, 0.5)
    assert p.average_r == pytest.approx(0.5)
    assert p.profit_factor == pytest.approx(2)
    assert p.max_drawdown_r == pytest.approx(2)
    sd = (sum((x - 0.5) ** 2 for x in [1, -1, 2, -1, -1, 3]) / 5) ** 0.5
    assert p.sharpe_per_trade == pytest.approx(0.5 / sd)
    assert p.lower_bound_r == pytest.approx(0.5 - 1.96 * sd / 6**0.5)
    assert p.upper_bound_r == pytest.approx(0.5 + 1.96 * sd / 6**0.5)
    assert p.sortino_per_trade == pytest.approx(0.5 / (3 / 6) ** 0.5)
    assert p.calmar is None
    assert p.profitable_months == 1.0
    assert perf([-1, 0.5, 1], gap=20).profitable_months == 0.5  # December -0.5, January +1
    assert perf([1, -1, 2, -1, -1, 3], gap=8, days=365).calmar == pytest.approx(1.5)


def test_figures_that_do_not_exist_are_not_filled_in() -> None:
    p = perf([])
    assert (p.trades, p.average_r, p.win_rate, p.sharpe_per_trade) == (0, None, None, None)
    p = perf([1])
    assert (p.lower_bound_r, p.profit_factor) == (None, None)
    assert any("no losing trades" in n for n in p.notes)
    drawdown_from_the_start = perf([-1, -1, 1])
    assert drawdown_from_the_start.max_drawdown_r == 2
    p = performance([result(1, missing_funding=3)], TC, T, END, 1)
    assert any("funding unknown at 3" in n for n in p.notes)


def test_open_trades_do_not_count() -> None:
    assert performance([result(5, closed_at=None), result(1)], TC, T, END, 1).trades == 1


def test_minimum_sample_size() -> None:
    few, enough = perf([1, 2] * 49 + [1], 100), perf([1, 2] * 50, 100)
    assert not few.sufficient
    assert any("99 closed trades, 100 needed" in n for n in few.notes)
    assert enough.sufficient
    assert ranking({"few": few, "enough": enough}) == {"enough": 1}
    assert ranking({"few": few}) == {}


def test_rank_is_not_recent_or_highest_profit() -> None:
    steady = perf([0.4, 0.1] * 50, 100)
    lucky = perf([-1] * 97 + [60, 60, 60], 100)  # far more profit, all of it recent
    assert lucky.net_r > steady.net_r
    assert lucky.average_r > steady.average_r
    assert ranking({"lucky": lucky, "steady": steady}) == {"steady": 1, "lucky": 2}


@pytest.mark.parametrize(
    ("a", "b", "verdict"),
    [
        ([1, 0.8] * 50, [0, -0.2] * 50, AblationVerdict.HELPS),
        ([0, -0.2] * 50, [1, 0.8] * 50, AblationVerdict.HARMS),
        ([1, -1] * 50, [1, -1.1] * 50, AblationVerdict.NO_EVIDENCE),
        ([1, 0.8] * 50, [0, -0.2] * 49, AblationVerdict.INSUFFICIENT_SAMPLE),
        ([1, 0.8] * 49, [0, -0.2] * 50, AblationVerdict.INSUFFICIENT_SAMPLE),
    ],
)
def test_ablation_needs_a_clear_difference(
    a: list[float], b: list[float], verdict: AblationVerdict
) -> None:
    x = compare("VOLUME", [result(r) for r in a], [result(r) for r in b], TC, T, END)
    assert x.verdict is verdict
    if verdict is AblationVerdict.HELPS:
        assert x.difference_r == pytest.approx(1)
        assert x.difference_low is not None
        assert 0 < x.difference_low < 1


# ---------------------------------------------------------------------- replay
def always(strategy: str = "always", every: int = 1) -> type[Strategy]:
    """A test strategy that wants to buy at every bar, with one setup per ``every`` bars."""

    class Always(Breakout):
        id = strategy

        def evaluate(self, ctx: StrategyContext) -> StrategySignal:
            c = ctx.frames[Timeframe.M5].last_close
            n = int((ctx.as_of - T) / timedelta(minutes=5)) // every
            return sig(
                entry=str(c),
                stop=str(c - 5),
                strategy=self.id,
                as_of=ctx.as_of,
                snapshot_id=ctx.snapshot_id,
                setup_id=f"{self.id} {n}",
                without=tuple(sorted(self.without)),
            )

    return Always


class Broken(Breakout):
    id = "broken"

    def evaluate(self, ctx: StrategyContext) -> StrategySignal:
        raise RuntimeError("bug in one strategy")


DATA = breakout_long()
FROM, TO = T + timedelta(days=1), T + timedelta(minutes=5 * len(DATA))


def play(
    *kinds: type[Strategy],
    start: datetime = FROM,
    end: datetime = TO,
    c: Any = None,
    data: Any = DATA,
) -> tuple[Any, Any, dict[Any, Ledger]]:
    h, c = history(data), c or cfg()
    slots = variants(kinds, c)
    books = replay_symbol(h, SYM, slots, lambda s, d, t: btc_view(d, t), start, end, {})
    run, journals = summarise(
        books, slots, c, symbols=(SYM,), start=start, end=end, digest=h.digest(end), funding={}
    )
    return run, journals, books


def test_identical_moments_and_reproducible_result() -> None:
    a, ja, _ = play(*STRATEGIES)
    b, jb, _ = play(*STRATEGIES)
    assert a == b
    assert ja == jb
    assert {r.evaluations for r in a.results} == {len(DATA) - 288}
    assert a.without == ("EVENT_RISK", "MICROSTRUCTURE")
    assert not any(r.rank for r in a.results)


def test_one_strategy_never_influences_another() -> None:
    alone, ja, _ = play(always("one"))
    together, jt, _ = play(Broken, always("one"), always("two"), *STRATEGIES)
    assert ja["one"] == jt["one"]
    assert [t.model_copy(update={"strategy_id": "one"}) for t in jt["two"]] == [
        t.model_copy(update={"setup_id": t.setup_id.replace("one", "two")}) for t in ja["one"]
    ]
    broken = next(r for r in together.results if r.strategy_id == "broken")
    assert broken.errors == broken.evaluations == len(DATA) - 288
    assert broken.overall.trades == 0
    assert jt["broken"] == []
    assert alone.results[0].overall == next(
        r.overall for r in together.results if r.strategy_id == "one"
    )
    assert len(ja["one"]) >= 2


def test_never_two_positions_or_two_entries_on_one_setup() -> None:
    _, j, books = play(always("busy"))
    trades = j["busy"]
    for x, y in itertools.pairwise(trades):
        assert x.closed_at is not None
        assert x.closed_at <= y.signal_at
    assert "position open" in books[("busy", None)].setups.values()
    _, j, _ = play(always("once", every=10_000))
    assert len(j["once"]) == 1


def test_replay_does_not_see_beyond_its_end() -> None:
    p = DATA[-1][3]
    future: list[Bar] = [(p, p + 50, p - 50, p + 40, 900)] * 30
    a, ja, _ = play(always("x"), Breakout)
    b, jb, _ = play(always("x"), Breakout, data=[*DATA, *future])
    assert ja == jb
    assert a.results == b.results


def test_the_run_id_covers_the_inputs() -> None:
    h, c = history(DATA), cfg()

    def rid(**over: Any) -> str:
        x: dict[str, Any] = {"d": h.digest(TO), "c": c, "s": (SYM,), "a": FROM, "b": TO, "f": {}}
        x |= over
        return run_id(x["d"], variants(STRATEGIES, x["c"]), x["c"], x["s"], x["a"], x["b"], x["f"])

    other = [
        rid(d=h.digest(FROM)),
        rid(c=cfg(costs={"base_slippage_bps": 3})),
        rid(s=(SYM, "ETHUSDT")),
        rid(a=T),
        rid(b=FROM + timedelta(hours=1)),
        rid(f={SYM: {FROM + timedelta(minutes=5): Decimal("0.0001")}}),
    ]
    assert rid() == rid()
    assert len({rid(), *other}) == 7


def test_ablation_covers_every_module_of_the_specification() -> None:
    run, _, books = play(*STRATEGIES)
    for r in run.results:
        assert [a.module for a in r.ablations] == [m.value for m in ABLATIONS]
        verdicts = {a.module: a.verdict for a in r.ablations}
        assert verdicts["AI_COMMITTEE"] is AblationVerdict.NOT_MEASURABLE
        assert verdicts["MICROSTRUCTURE"] is AblationVerdict.NOT_MEASURABLE
        assert verdicts["BTC_INFLUENCE"] is AblationVerdict.INSUFFICIENT_SAMPLE
    sweep = next(r for r in run.results if r.strategy_id == "sweep")
    assert {a.module: a.verdict for a in sweep.ablations}["SMC"] is AblationVerdict.NOT_APPLICABLE
    assert ("breakout", Module.PULLBACK) in books
    assert ("trend", Module.VOLUME) not in books


@pytest.mark.parametrize(("bear", "bull", "expected"), [(31, 0, False), (31, 69, True)])
def test_a_regime_is_not_conclusive_while_the_whole_is_not(
    bear: int, bull: int, expected: bool
) -> None:
    c = cfg()
    slots = variants([Breakout], c)
    books = {k: Ledger() for k in slots}
    books[("breakout", None)].trades = [
        result(0.1, i % 50, regime=r)
        for r, n in ((RegimeLabel.BEAR_TREND, bear), (RegimeLabel.BULL_TREND, bull))
        for i in range(n)
    ]
    run, _ = summarise(
        books, slots, c, symbols=(SYM,), start=T, end=END, digest={"x": "y"}, funding={}
    )
    r = run.results[0]
    assert r.overall.sufficient is expected
    assert {p.sufficient for p in r.by_regime.values()} == {expected}


# ------------------------------------------------------------------ governance
class Clock:
    def __init__(self) -> None:
        self.t = T

    def __call__(self) -> datetime:
        self.t += timedelta(minutes=1)
        return self.t


@pytest.fixture
def conn() -> sqlite3.Connection:
    return connect(":memory:")


@pytest.fixture
def registry(conn: sqlite3.Connection) -> Registry:
    return Registry(StrategyRepository(conn), Clock())


def evidence(
    s: Strategy, stage: ValidationStage, passed: bool = True, **over: Any
) -> ValidationRun:
    base: dict[str, Any] = {
        "run_id": f"{s.id}-{s.version}-{stage.value}-{passed}",
        "stage": stage,
        "strategy_id": s.id,
        "strategy_version": s.version,
        "parameter_hash": s.parameter_hash(),
        "passed": passed,
        "finished_at": T,
        "summary": "synthetic",
    }
    return ValidationRun.model_validate({**base, **over})


def validate_all(r: Registry, s: Strategy, skip: Sequence[ValidationStage] = ()) -> None:
    r.register(s)
    for stage in ValidationStage:
        if stage not in skip:
            r.record_validation(evidence(s, stage))


def test_a_version_is_fixed_once_registered(registry: Registry) -> None:
    v = registry.register(Breakout(cfg()))
    assert v.status is StrategyStatus.RESEARCH
    assert registry.register(Breakout(cfg())) == v
    with pytest.raises(GovernanceError, match="give it a new version"):
        registry.register(Breakout(cfg(strategies__breakout={"min_body_atr": Decimal("0.6")})))
    changed = {"min_body_atr": Decimal("0.6"), "version": "1.1.0"}
    assert registry.register(Breakout(cfg(strategies__breakout=changed))).version == "1.1.0"
    with pytest.raises(GovernanceError, match="complete strategy"):
        registry.register(Breakout(cfg(), {Module.VOLUME}))


def test_approval_needs_every_stage_and_a_person(registry: Registry) -> None:
    s = Breakout(cfg())
    registry.register(s)
    with pytest.raises(GovernanceError, match="RESEARCH"):
        registry.approve(s.id, s.version, "A Person")
    validate_all(registry, s)
    v = registry.get(s.id, s.version)
    assert v is not None
    assert v.status is StrategyStatus.IN_VALIDATION  # all stages passed, still not active
    assert not registry.active(s)
    with pytest.raises(GovernanceError, match="name of the person"):
        registry.approve(s.id, s.version, "  ")
    v = registry.approve(s.id, s.version, "A Person")
    assert (v.status, v.approved_by) == (StrategyStatus.APPROVED, "A Person")
    assert registry.active(s)
    assert not registry.active(Breakout(cfg(strategies__breakout={"max_age_minutes": 200})))
    assert not registry.active(Breakout(cfg(), {Module.VOLUME}))


@pytest.mark.parametrize("stage", list(ValidationStage))
def test_one_missing_stage_blocks_approval(registry: Registry, stage: ValidationStage) -> None:
    s = Breakout(cfg())
    validate_all(registry, s, skip=[stage])
    with pytest.raises(GovernanceError, match=stage.value):
        registry.approve(s.id, s.version, "A Person")
    assert not registry.active(s)


def test_a_failed_validation_ends_an_approval(registry: Registry) -> None:
    s = Breakout(cfg())
    validate_all(registry, s)
    registry.approve(s.id, s.version, "A Person")
    v = registry.record_validation(evidence(s, ValidationStage.PAPER_TRADING, False))
    assert v.status is StrategyStatus.REJECTED
    assert not registry.active(s)
    with pytest.raises(GovernanceError, match="REJECTED"):
        registry.record_validation(evidence(s, ValidationStage.PAPER_TRADING, True, run_id="new"))
    with pytest.raises(GovernanceError, match="REJECTED"):
        registry.approve(s.id, s.version, "A Person")


def test_evidence_is_about_exactly_this_version(registry: Registry) -> None:
    s = Breakout(cfg())
    with pytest.raises(GovernanceError, match="unknown strategy version"):
        registry.record_validation(evidence(s, ValidationStage.BACKTEST))
    registry.register(s)
    with pytest.raises(GovernanceError, match="other parameters"):
        registry.record_validation(evidence(s, ValidationStage.BACKTEST, parameter_hash="x"))
    assert SIGNAL_REPLAY not in {x.value for x in ValidationStage}
    body = evidence(s, ValidationStage.BACKTEST).model_dump()
    with pytest.raises(ValidationError):
        ValidationRun.model_validate({**body, "stage": SIGNAL_REPLAY})


def test_a_new_approved_version_replaces_the_old_one(registry: Registry) -> None:
    old = Breakout(cfg())
    new = Breakout(cfg(strategies__breakout={"version": "1.1.0"}))
    for s in (old, new):
        validate_all(registry, s)
        registry.approve(s.id, s.version, "A Person")
    assert not registry.active(old)
    assert registry.active(new)
    v = registry.retire(new.id, new.version, "A Person", "no longer wanted")
    assert v.status is StrategyStatus.RETIRED
    assert not registry.active(new)


def test_the_best_result_promotes_nothing(conn: sqlite3.Connection, registry: Registry) -> None:
    """A stored run with a perfect, sufficient record leaves every status unchanged."""
    before = [registry.register(cls(cfg())) for cls in STRATEGIES]
    run, journals, _ = play(*STRATEGIES)
    best = perf([1, 0.9] * 100, 100)
    top = run.results[0].model_copy(update={"overall": best, "rank": 1})
    StrategyRepository(conn).save_run(
        run.model_copy(update={"results": (top, *run.results[1:])}), journals, T
    )
    assert [registry.get(v.strategy_id, v.version) for v in before] == before
    assert not any(registry.active(cls(cfg())) for cls in STRATEGIES)


# --------------------------------------------------------------------- storage
def test_runs_and_journals_are_kept_apart_and_unchanged(conn: sqlite3.Connection) -> None:
    repo = StrategyRepository(conn)
    run, journals, _ = play(always("one"), always("two", every=3))
    assert repo.save_run(run, journals, T)
    assert not repo.save_run(run, journals, T)
    assert repo.run(run.run_id) == run
    assert repo.journal(run.run_id, "one") == journals["one"] != journals["two"]
    assert repo.run_ids() == [(run.run_id, T)]
    other = {**journals, "one": journals["one"][:-1]}
    with pytest.raises(NotReproducibleError):
        repo.save_run(run, other, T)
    swapped = {"one": journals["two"], "two": journals["one"]}
    with pytest.raises(ValueError, match="own journal"):
        repo.save_run(run.model_copy(update={"run_id": "x"}), swapped, T)


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE strategy_versions SET parameter_hash='x'",
        "DELETE FROM strategy_versions",
        "UPDATE strategy_status SET status='APPROVED'",
        "DELETE FROM strategy_status",
        "UPDATE validation_runs SET payload='{}'",
        "DELETE FROM validation_runs",
        "UPDATE tournament_runs SET payload='{}'",
        "UPDATE tournament_trades SET payload='{}'",
    ],
)
def test_the_record_cannot_be_changed(
    conn: sqlite3.Connection, registry: Registry, sql: str
) -> None:
    validate_all(registry, Breakout(cfg()))
    run, journals, _ = play(always("one"))
    StrategyRepository(conn).save_run(run, journals, T)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute(sql)


# ------------------------------------------------------------------------ desk
def test_only_an_approved_and_complete_signal_is_a_candidate(registry: Registry) -> None:
    c = cfg()
    strategies = [cls(c) for cls in STRATEGIES]
    good = [sig(strategy=s.id, strategy_version=s.version) for s in strategies]
    assert desk.candidates(good, strategies, registry) == ()
    s = strategies[0]
    validate_all(registry, s)
    assert desk.candidates(good, strategies, registry) == ()
    registry.approve(s.id, s.version, "A Person")
    assert desk.candidates(good, strategies, registry) == (good[0],)
    study = [x.model_copy(update={"without": ("VOLUME",)}) for x in good]
    assert desk.candidates(study, strategies, registry) == ()
    old = [x.model_copy(update={"strategy_version": "0.9.0"}) for x in good]
    assert desk.candidates(old, strategies, registry) == ()


def test_the_committee_refuses_a_study_signal() -> None:
    from btcbot.committee.snapshot import SnapshotInputs, build_snapshot

    x = SnapshotInputs(SYM, T, {}, candidates=(sig(without=("VOLUME",)),))
    with pytest.raises(ValueError, match="switched-off checks"):
        build_snapshot(x, cfg())


@pytest.fixture
def stored(tmp_path: Path) -> str:
    """A database with the breakout situation as stored candles."""
    path = str(tmp_path / "t.sqlite")
    c = connect(path)
    repo, h = MarketRepository(c), history(DATA)
    from btcbot.data.resample import resample

    c5 = candles(DATA)
    repo.upsert_candles(c5)
    for _, tf in h.analyses:
        if tf is not Timeframe.M5:
            repo.upsert_candles(resample(c5, tf, c5[-1].close_time, c5[-1].close_time))
    c.close()
    return path


def test_from_stored_data_to_a_snapshot_without_candidates(stored: str) -> None:
    conn = connect(stored)
    view = desk.look(conn, cfg(), Registry(StrategyRepository(conn), Clock()), SYM, TO)
    assert [s.strategy_id for s in view.signals] == [c.id for c in STRATEGIES]
    assert {s.action for s in view.signals} == {SignalAction.NO_TRADE}
    assert len({s.snapshot_id for s in view.signals}) == 1
    assert view.candidates == ()
    assert "no strategy candidate in a permitted direction" in view.snapshot.blockers


# ------------------------------------------------------------------- CLI and API
def out(capsys: pytest.CaptureFixture[str]) -> Any:
    return json.loads(capsys.readouterr().out)


def test_cli_replay_leaderboard_and_journal(
    stored: str, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["--db", stored, "replay", "--symbols", SYM, "--start", FROM.isoformat()]
    assert cli.main(args) == 0
    first = out(capsys)
    assert first["stored"] == "new"
    assert first["ranked"] is False
    assert "not a backtest" in first["kind"]
    assert cli.main(args) == 0
    assert out(capsys)["stored"] == "identical to the stored run"
    assert cli.main(["--db", stored, "leaderboard"]) == 0
    assert out(capsys)["run_id"] == first["run_id"]
    assert cli.main(["--db", stored, "journal", "breakout"]) == 0
    assert isinstance(out(capsys), list)
    assert cli.main(["--db", stored, "strategies"]) == 0
    assert {x["status"] for x in out(capsys)} == {"RESEARCH"}
    assert cli.main(["--db", stored, "signals", "--symbol", SYM, "--at", TO.isoformat()]) == 0
    assert out(capsys)["candidates"] == []
    with pytest.raises(SystemExit, match="no stored"):
        cli.main(["--db", stored, "replay", "--symbols", "ETHUSDT"])


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize(
    ("stdin", "message"),
    [
        (io.StringIO("breakout 1.0.0\n"), "person at a terminal"),
        (Terminal("yes\n"), "not approved"),
        (Terminal("breakout 1.0.0\n"), "cannot approve a version that is RESEARCH"),
    ],
)
def test_cli_approve_needs_a_person_and_evidence(
    stored: str, monkeypatch: pytest.MonkeyPatch, stdin: Any, message: str
) -> None:
    cli.main(["--db", stored, "strategies"])
    monkeypatch.setattr("sys.stdin", stdin)
    with pytest.raises(SystemExit, match=message):
        cli.main(["--db", stored, "approve", "breakout", "1.0.0", "--by", "A Person"])


def test_api_shows_the_tournament(
    stored: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def get(db: Path) -> Any:
        web = TestClient(create_app(load_config(), db), base_url="http://127.0.0.1")
        r = web.get("/api/v1/tournament")
        assert r.status_code == 200
        return r.json()

    none = get(tmp_path / "missing.sqlite")
    assert none["latest_run"] is None
    assert not (tmp_path / "missing.sqlite").exists()
    assert {x["status"] for x in none["strategies"]} == {None}
    cli.main(["--db", stored, "replay", "--symbols", SYM, "--start", FROM.isoformat()])
    full = get(Path(stored))
    assert {x["status"] for x in full["strategies"]} == {"RESEARCH"}
    assert not any(x["may_give_candidates"] for x in full["strategies"])
    assert full["latest_run"]["results"]
    old = tmp_path / "old.sqlite"
    sqlite3.connect(old).close()
    assert get(old)["latest_run"] is None


def test_nothing_in_the_tournament_can_reach_risk_or_accounts() -> None:
    folder = Path(btcbot.tournament.__file__).parent
    for file in folder.glob("*.py"):
        for n in ast.walk(ast.parse(file.read_text("utf-8"))):
            if isinstance(n, ast.ImportFrom):
                assert not (n.module or "").startswith(
                    ("btcbot.risk", "btcbot.account", "btcbot.execution", "btcbot.state")
                )
            if isinstance(n, ast.Attribute):
                assert n.attr != "risk" or file.name == "desk.py", "no use of risk settings"
