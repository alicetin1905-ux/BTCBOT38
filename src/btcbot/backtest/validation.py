"""The judgement of a strategy version (spec §21). The limits are in ``[validation]`` and were
fixed before the first result. Too few trades is never a pass and never a failure."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal

import numpy as np

from btcbot.backtest.metrics import week
from btcbot.backtest.statistics import (
    by_group,
    deflated_sharpe,
    mean_interval,
    monte_carlo,
    overfit_probability,
)
from btcbot.config.models import AppConfig, ValidationConfig
from btcbot.contracts.research import (
    BacktestResult,
    BacktestTrade,
    Fold,
    MonteCarloSummary,
    Outcome,
    Sample,
    StageVerdict,
    StrategyStudy,
    ValidationStage,
    WalkForward,
)

Trades = Sequence[BacktestTrade]
_S, _O = ValidationStage, Outcome


def sample(trades: Trades, v: ValidationConfig, r: Sequence[float] | None = None) -> Sample:
    x = [float(t.net_r) for t in trades] if r is None else list(r)
    if not x:
        return Sample(trades=0)
    interval = mean_interval(
        x, [week(t.opened_at) for t in trades], v.bootstrap_samples, float(v.confidence_pct)
    )
    low, high = interval or (None, None)
    return Sample(trades=len(x), average_r=float(np.mean(x)), low=low, high=high)


def _average(trades: Trades) -> Sample:
    """Without an interval, for the many small windows."""
    if not trades:
        return Sample(trades=0)
    return Sample(trades=len(trades), average_r=float(np.mean([float(t.net_r) for t in trades])))


def _between(trades: Trades, start: datetime, end: datetime, closed: bool) -> list[BacktestTrade]:
    """Signals in [start, end). ``closed``: only results that were known at ``end``, so that
    nothing learned from a window comes from after it."""
    return [t for t in trades if start <= t.signal_at < end and (not closed or t.closed_at <= end)]


def walk_forward(
    variants: Mapping[str, Trades], standard: str, start: datetime, end: datetime, cfg: AppConfig
) -> WalkForward:
    """Choose on training, check on validation, measure on the days after it, move on.

    The best average in training is kept if it also beats the standard parameters in the
    validation period; otherwise, or with too few trades, the standard parameters are used.
    """
    b, v = cfg.backtest, cfg.validation
    train, check, test = (
        timedelta(days=x) for x in (b.training_days, b.validation_days, b.out_of_sample_days)
    )
    folds: list[Fold] = []
    chosen_test: list[BacktestTrade] = []
    standard_test: list[BacktestTrade] = []
    trained: list[float] = []
    a = start
    while a + train + check + test <= end:
        t1, t2, t3 = a + train, a + train + check, a + train + check + test
        known = {k: _between(x, a, t1, True) for k, x in variants.items()}
        able = {k: x for k, x in known.items() if len(x) >= v.min_fold_trades}
        best = standard
        if able:
            averages = {k: _average(x).average_r or 0.0 for k, x in able.items()}
            # Ties go to the standard parameters, then to the first name.
            best = min(averages, key=lambda k: (-averages[k], k != standard, k))
            if best != standard:
                mine = _average(_between(variants[best], t1, t2, True)).average_r
                base = _average(_between(variants[standard], t1, t2, True)).average_r
                if mine is None or (base is not None and mine <= base):
                    best = standard
        out = _between(variants[best], t2, t3, False)
        plain = _between(variants[standard], t2, t3, False)
        folds.append(
            Fold(
                train_start=a,
                validation_start=t1,
                test_start=t2,
                test_end=t3,
                chosen=best,
                train=_average(known[best]),
                validation=_average(_between(variants[best], t1, t2, True)),
                test=_average(out),
                standard_test=_average(plain),
            )
        )
        chosen_test += out
        standard_test += plain
        trained += [float(t.net_r) for t in known[best]]
        a += test
    with_trades = [f.test.average_r for f in folds if f.test.average_r is not None]
    result = sample(chosen_test, v)
    before = float(np.mean(trained)) if trained else 0.0
    return WalkForward(
        folds=tuple(folds),
        chosen=result,
        standard=sample(standard_test, v),
        windows_positive=float(np.mean([x > 0 for x in with_trades])) if with_trades else None,
        efficiency=result.average_r / before
        if result.average_r is not None and before > 0
        else None,
    )


def adverse_funding(trades: Trades, cfg: AppConfig) -> Sample:
    """Every funding moment without a known rate costs money, on the whole position."""
    rate = cfg.backtest.adverse_funding_pct / 100
    r = []
    for t in trades:
        unit = abs(t.entry_price - t.initial_stop) * t.quantity
        r.append(float((t.net_pnl - rate * t.missing_funding * t.notional) / unit))
    return sample(trades, cfg.validation, r)


def overfitting(
    variants: Mapping[str, Trades], start: datetime, end: datetime, blocks: int
) -> float | None:
    """On weekly results in R, one column per parameter set."""
    weeks = max(1, (end - start) // timedelta(days=7))
    table = np.zeros((weeks, len(variants)))
    for j, k in enumerate(sorted(variants)):
        for t in variants[k]:
            i = (t.signal_at - start) // timedelta(days=7)
            if i < weeks:
                table[i, j] += float(t.net_r)
    return overfit_probability(table, blocks)


def sharpe(trades: Trades) -> float | None:
    r = [float(t.net_r) for t in trades]
    sd = float(np.std(r, ddof=1)) if len(r) >= 2 else 0.0
    return float(np.mean(r)) / sd if sd > 0 else None


def shuffled(trades: Trades, cfg: AppConfig) -> MonteCarloSummary | None:
    if not trades:
        return None
    v = cfg.validation
    zero = Decimal(0)
    m = monte_carlo(
        [float(t.net_pnl / t.equity_before) for t in trades],
        [float((t.fees + t.slippage + max(zero, t.funding)) / t.equity_before) for t in trades],
        [week(t.opened_at) for t in trades],
        v.monte_carlo_runs,
        float(v.ruin_loss_pct),
    )
    return MonteCarloSummary.model_validate(m, from_attributes=True)


def study(
    *,
    identity: tuple[str, str, str],
    signals: int,
    trades: Mapping[str, Trades],  # per parameter set, on the same period
    slot: str,  # the standard parameters
    standard: BacktestResult,
    costs: Mapping[str, BacktestResult],
    limit_entry: BacktestResult,
    cfg: AppConfig,
) -> StrategyStudy:
    v, mine = cfg.validation, trades[slot]
    start, end = standard.period_start, standard.period_end
    ratios = [x for k in trades if (x := sharpe(trades[k])) is not None]
    body = {
        "strategy_id": identity[0],
        "strategy_version": identity[1],
        "parameter_hash": identity[2],
        "signals": signals,
        "standard": standard,
        "costs": dict(costs),
        "limit_entry": limit_entry,
        "adverse_funding": adverse_funding(mine, cfg),
        "regimes": {k: sample(x, v) for k, x in by_group(mine, lambda t: t.regime.value).items()},
        "variants": {k: sample(x, v) for k, x in sorted(trades.items()) if k != slot},
        "walk_forward": walk_forward(trades, slot, start, end, cfg),
        "overfit_probability": overfitting(trades, start, end, v.overfit_blocks),
        "deflated_sharpe": deflated_sharpe([float(t.net_r) for t in mine], ratios),
        "monte_carlo": shuffled(mine, cfg),
    }
    draft = StrategyStudy.model_validate({**body, "verdicts": ()})
    return StrategyStudy.model_validate({**body, "verdicts": judge(draft, cfg)})


# ------------------------------------------------------------------- verdicts
def _positive(name: str, average: float | None, low: float | None) -> str | None:
    """Why this is not a positive result, or None."""
    if average is None or average <= 0:
        return f"{name}: average {average or 0:+.3f} R is not positive"
    if low is None or low <= 0:
        shown = "unknown" if low is None else f"{low:+.3f}"
        return f"{name}: average {average:+.3f} R may be chance (lower bound {shown})"
    return None


def _judged(stage: ValidationStage, problems: Sequence[str | None], good: str) -> StageVerdict:
    wrong = [p for p in problems if p]
    return StageVerdict(
        stage=stage, outcome=_O.FAIL if wrong else _O.PASS, reason="; ".join(wrong) or good
    )


def judge(s: StrategyStudy, cfg: AppConfig) -> tuple[StageVerdict, ...]:
    """All stages that history can answer. The final test and paper trading come later."""
    v, need = cfg.validation, cfg.tournament.min_trades
    n = s.standard.total_trades
    later = (
        StageVerdict(
            stage=_S.OUT_OF_SAMPLE,
            outcome=_O.NOT_RUN,
            reason="the final test period stays closed until all other stages have passed",
        ),
        StageVerdict(stage=_S.PAPER_TRADING, outcome=_O.NOT_RUN, reason="needs live paper trading"),
    )
    if n < need:
        few = f"{n} closed trades, at least {need} needed"
        stages = (
            _S.SAMPLE_SIZE,
            _S.BACKTEST,
            _S.WALK_FORWARD,
            _S.COST_SENSITIVITY,
            _S.MONTE_CARLO,
            _S.REGIME_ANALYSIS,
        )
        return (
            *(StageVerdict(stage=x, outcome=_O.INCONCLUSIVE, reason=few) for x in stages),
            *later,
        )
    size = StageVerdict(stage=_S.SAMPLE_SIZE, outcome=_O.PASS, reason=f"{n} closed trades")
    return (
        size,
        _backtest(s.standard, v),
        _walk(s, v),
        _cost(s, v),
        _luck(s, v),
        _regimes(s, v, cfg.tournament.min_trades_per_regime),
        *later,
    )


def _backtest(r: BacktestResult, v: ValidationConfig) -> StageVerdict:
    factor = r.profit_factor
    return _judged(
        _S.BACKTEST,
        [
            _positive("net result", r.expectancy_r, r.expectancy_low),
            f"net loss {r.net_pnl:.2f} USDT" if r.net_pnl <= 0 else None,
            f"profit factor {factor:.2f} is not above {v.min_profit_factor}"
            if factor is not None and factor <= float(v.min_profit_factor)
            else None,
            f"drawdown {r.max_drawdown_pct:.1f}% exceeds {v.max_drawdown_pct}%"
            if r.max_drawdown_pct > float(v.max_drawdown_pct)
            else None,
        ],
        f"average {r.expectancy_r or 0:+.3f} R, drawdown {r.max_drawdown_pct:.1f}%",
    )


def _walk(s: StrategyStudy, v: ValidationConfig) -> StageVerdict:
    w, p = s.walk_forward, s.overfit_probability
    share = w.windows_positive or 0.0
    near = [x.average_r or 0.0 for x in s.variants.values()]
    robust = float(np.mean([x > 0 for x in near])) if near else 0.0
    return _judged(
        _S.WALK_FORWARD,
        [
            _positive("chosen parameters in the test windows", w.chosen.average_r, w.chosen.low),
            "standard parameters lose in the test windows"
            if (w.standard.average_r or 0) <= 0
            else None,
            f"only {share:.0%} of the test windows positive"
            if share < float(v.min_windows_positive)
            else None,
            f"probability of overfitting {'unknown' if p is None else format(p, '.0%')}"
            if p is None or p >= float(v.max_overfit_probability)
            else None,
            f"only {robust:.0%} of the neighbouring parameters positive"
            if robust < float(v.min_variants_positive)
            else None,
        ],
        f"average {w.chosen.average_r or 0:+.3f} R in {len(w.folds)} test windows",
    )


def _cost(s: StrategyStudy, v: ValidationConfig) -> StageVerdict:
    first = f"costs x{v.cost_multipliers[0]}"
    dearer = s.costs[first]
    return _judged(
        _S.COST_SENSITIVITY,
        [
            None
            if (dearer.expectancy_r or 0) > 0
            else f"{first}: average {dearer.expectancy_r or 0:+.3f} R is not positive",
            None
            if (s.adverse_funding.average_r or 0) > 0
            else f"with adverse funding: average {s.adverse_funding.average_r or 0:+.3f} R",
        ],
        f"average {dearer.expectancy_r or 0:+.3f} R with {first}",
    )


def _luck(s: StrategyStudy, v: ValidationConfig) -> StageVerdict:
    m = s.monte_carlo
    assert m is not None
    return _judged(
        _S.MONTE_CARLO,
        [
            f"drawdown of {m.drawdown_95_pct:.0f}% in one of 20 histories"
            if m.drawdown_95_pct > float(v.monte_carlo_max_drawdown_pct)
            else None,
            f"probability {m.ruin_probability:.1%} of losing {v.ruin_loss_pct}%"
            if m.ruin_probability > float(v.max_ruin_probability)
            else None,
            f"probability {m.loss_probability:.0%} of ending with a loss"
            if m.loss_probability > float(v.max_loss_probability)
            else None,
        ],
        f"drawdown at most {m.drawdown_95_pct:.0f}% in 19 of 20 histories",
    )


def _regimes(s: StrategyStudy, v: ValidationConfig, enough: int) -> StageVerdict:
    judged = {k: x for k, x in s.regimes.items() if x.trades >= enough}
    good = [k for k, x in judged.items() if (x.average_r or 0) > 0]
    bad = [k for k, x in judged.items() if x.high is not None and x.high < 0]
    if len(judged) < v.min_regimes:
        return StageVerdict(
            stage=_S.REGIME_ANALYSIS,
            outcome=_O.INCONCLUSIVE,
            reason=f"{len(judged)} regimes with at least {enough} trades, {v.min_regimes} needed",
        )
    return _judged(
        _S.REGIME_ANALYSIS,
        [
            f"positive in only {len(good)} regimes" if len(good) < v.min_regimes else None,
            f"loses in {', '.join(bad)}" if bad else None,
        ],
        f"positive in {', '.join(good)}",
    )


def judge_holdout(r: BacktestResult, v: ValidationConfig) -> StageVerdict:
    if r.total_trades < v.min_holdout_trades:
        return StageVerdict(
            stage=_S.OUT_OF_SAMPLE,
            outcome=_O.INCONCLUSIVE,
            reason=f"{r.total_trades} closed trades, at least {v.min_holdout_trades} needed",
        )
    return _judged(
        _S.OUT_OF_SAMPLE,
        [
            f"average {r.expectancy_r or 0:+.3f} R is not positive"
            if (r.expectancy_r or 0) <= 0
            else None,
            f"drawdown {r.max_drawdown_pct:.1f}% exceeds {v.max_drawdown_pct}%"
            if r.max_drawdown_pct > float(v.max_drawdown_pct)
            else None,
        ],
        f"average {r.expectancy_r or 0:+.3f} R in {r.total_trades} trades",
    )


def ready_for_holdout(s: StrategyStudy) -> list[str]:
    """Stages that keep the final test period closed."""
    later = (_S.OUT_OF_SAMPLE, _S.PAPER_TRADING)
    return [
        f"{x.stage.value}: {x.outcome.value}"
        for x in s.verdicts
        if x.stage not in later and x.outcome is not _O.PASS
    ]
