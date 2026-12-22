"""Test a proposal as a new version, next to the active one.

The candidate exists only in memory and in the experiment record. The configuration file, the
active version and its approval are not touched. An experiment is stored before it runs,
so a run that was stopped still counts, and every next attempt on the same history needs a
higher confidence: with enough attempts, something always looks good by luck.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from btcbot.backtest.recording import record
from btcbot.backtest.study import run_study
from btcbot.backtest.validation import ready_for_holdout
from btcbot.config.loader import fingerprint
from btcbot.config.models import AppConfig
from btcbot.contracts.experiments import (
    ChangeProposal,
    Conclusion,
    Experiment,
    ExperimentResult,
)
from btcbot.contracts.research import BacktestRun, Outcome, StrategyStudy
from btcbot.core.time import utc_now
from btcbot.storage.backtest_repo import BacktestRepository
from btcbot.storage.db import connect
from btcbot.storage.experiment_repo import ExperimentRepository
from btcbot.storage.strategy_repo import StrategyRepository
from btcbot.strategies.base import Strategy
from btcbot.strategies.catalog import STRATEGIES


class ExperimentError(RuntimeError):
    pass


def _strategy(cfg: AppConfig, strategy_id: str) -> Strategy:
    cls = next((c for c in STRATEGIES if c.id == strategy_id), None)
    if cls is None:
        raise ExperimentError(f"unknown strategy {strategy_id}")
    return cls(cfg)


def candidate(cfg: AppConfig, p: ChangeProposal, version: str, confidence: float) -> AppConfig:
    """The settings of the candidate. Only parameters of this strategy can differ, plus a
    stricter confidence. Risk, costs, targets and every other section stay as they are."""
    raw: dict[str, Any] = cfg.model_dump()
    sections = {
        "common": raw["strategies"]["common"],
        p.strategy_id: raw["strategies"][p.strategy_id],
    }
    for path, value in p.changes.items():
        section, _, name = path.partition(".")
        if section not in sections or name not in sections[section] or name == "version":
            raise ExperimentError(f"{path} is not a parameter of {p.strategy_id}")
        if isinstance(value, bool) or not isinstance(value, int | float | str):
            raise ExperimentError(f"{path} needs a number")
        sections[section][name] = value
    raw["strategies"][p.strategy_id]["version"] = version
    raw["validation"]["confidence_pct"] = str(confidence)
    try:
        return AppConfig.model_validate(raw)
    except ValidationError as e:
        raise ExperimentError(f"not a valid setting: {e.errors()[0]['msg']}") from e


def confidence_for(cfg: AppConfig, attempt: int) -> float:
    """The allowed chance of a false discovery is divided over all looks at this history."""
    return round(100 - (100 - float(cfg.validation.confidence_pct)) / attempt, 6)


def _next_version(base: str, taken: Callable[[str], bool]) -> str:
    major, minor, patch = (int(x) for x in base.split("."))
    while True:
        patch += 1
        if not taken(v := f"{major}.{minor}.{patch}"):
            return v


def conclude(s: StrategyStudy) -> Conclusion:
    if any(v.outcome is Outcome.FAIL for v in s.verdicts):
        return Conclusion.REJECTED
    return Conclusion.INCONCLUSIVE if ready_for_holdout(s) else Conclusion.READY_FOR_FINAL_TEST


def prepare(
    db: str,
    cfg: AppConfig,
    p: ChangeProposal,
    base: BacktestRun,
    at: datetime,
) -> tuple[Experiment, AppConfig]:
    """Everything that is fixed before the run, stored as one attempt."""
    if not p.testable:
        raise ExperimentError(f"a {p.kind.value} proposal needs new code before it can be tested")
    active = _strategy(cfg, p.strategy_id)
    if active.version != p.base_version:
        raise ExperimentError(f"this was proposed for {p.base_version}, not {active.version}")
    if not any(
        (s.strategy_id, s.strategy_version, s.parameter_hash)
        == (p.strategy_id, active.version, active.parameter_hash())
        for s in base.strategies
    ):
        raise ExperimentError("the base run has not tested the active version with these settings")
    symbols = tuple(s for s in base.symbols if s not in p.exclude_symbols)
    if not symbols or len(symbols) != len(base.symbols) - len(p.exclude_symbols):
        raise ExperimentError("the coins to leave out must be in the run, and not be all of them")
    conn = connect(db)
    try:
        repo, store = ExperimentRepository(conn), StrategyRepository(conn)
        known = repo.experiments()
        if any(e.proposal_id == p.proposal_id and r is not None for e, r in known):
            raise ExperimentError("this proposal has been tested")
        attempt = repo.attempts(p.strategy_id) + 2  # the first look was the original version
        if attempt > cfg.challenger.max_attempts:
            raise ExperimentError(
                f"{p.strategy_id} has had {attempt - 1} looks at this history: new data is needed"
            )
        planned = {e.candidate_version for e, _ in known if e.strategy_id == p.strategy_id}
        version = _next_version(
            p.base_version,
            lambda v: v in planned or store.version(p.strategy_id, v) is not None,
        )
        sure = confidence_for(cfg, attempt)
        changed = candidate(cfg, p, version, sure)
        new = _strategy(changed, p.strategy_id)
        if p.changes and _same_parameters(new, active):
            raise ExperimentError("the proposal changes nothing")
        repo.add_proposal(p)
        e = Experiment(
            experiment_id=uuid.uuid4().hex,
            proposal_id=p.proposal_id,
            strategy_id=p.strategy_id,
            attempt=attempt,
            candidate_version=version,
            parameter_hash=new.parameter_hash(),
            config_fingerprint=fingerprint(changed),
            symbols=symbols,
            period_start=base.period_start,
            data_end=base.data_end,
            confidence_pct=sure,
            started_at=at,
        )
        repo.start(e)
    finally:
        conn.close()
    return e, changed


def _same_parameters(a: Strategy, b: Strategy) -> bool:
    def body(s: Strategy) -> dict[str, Any]:
        p = s.parameters()
        return {**p, "own": {k: v for k, v in p["own"].items() if k != "version"}}

    return body(a) == body(b)


def run_experiment(
    db: str,
    cfg: AppConfig,
    p: ChangeProposal,
    base: BacktestRun,
    *,
    cache: Path | None = None,
    jobs: int = 1,
    say: Callable[[str], None] = lambda _: None,
    clock: Callable[[], datetime] = utc_now,
) -> tuple[Experiment, ExperimentResult, BacktestRun]:
    """The complete validation of the candidate on the development period of ``base``. The final
    test period stays closed; paper trading and the approval by a person remain."""
    e, changed = prepare(db, cfg, p, base, clock())
    say(f"attempt {e.attempt}: {p.strategy_id} {e.candidate_version}, {e.confidence_pct}% sure")
    run, journals, curves = run_study(
        db,
        changed,
        e.symbols,
        e.period_start,
        e.data_end,
        cache=cache,
        jobs=jobs,
        say=say,
        only=p.strategy_id,
    )
    done = run.strategies[0]
    result = ExperimentResult(
        experiment_id=e.experiment_id,
        run_id=run.run_id,
        conclusion=conclude(done),
        verdicts=done.verdicts,
        trades=done.standard.total_trades,
        average_r=done.standard.expectancy_r,
        finished_at=clock(),
    )
    conn = connect(db)
    try:
        runs = BacktestRepository(conn)
        runs.save_run(run, journals, curves, clock())
        ExperimentRepository(conn).finish(result)
        record(runs, StrategyRepository(conn), run, changed)
    finally:
        conn.close()
    return e, result, run


def rebuild(db: str, cfg: AppConfig, experiment_id: str) -> tuple[AppConfig, BacktestRun]:
    """The settings and the run of a finished experiment, for its final test."""
    conn = connect(db)
    try:
        repo = ExperimentRepository(conn)
        done = [(e, r) for e, r in repo.experiments() if r and e.experiment_id == experiment_id]
        if not done:
            raise ExperimentError("no finished experiment with this id")
        e, r = done[0]
        if r.conclusion is not Conclusion.READY_FOR_FINAL_TEST:
            raise ExperimentError(f"this experiment is {r.conclusion.value}")
        p, run = repo.proposal(e.proposal_id), BacktestRepository(conn).run(r.run_id)
        assert p is not None
        assert run is not None
    finally:
        conn.close()
    changed = candidate(cfg, p, e.candidate_version, e.confidence_pct)
    if fingerprint(changed) != e.config_fingerprint:
        raise ExperimentError("the settings have changed since this experiment")
    return changed, run
