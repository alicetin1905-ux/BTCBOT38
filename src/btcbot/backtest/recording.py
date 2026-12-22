"""From a finished study to evidence in the strategy register."""

from __future__ import annotations

from btcbot.config.models import AppConfig
from btcbot.contracts.research import BacktestRun, Outcome
from btcbot.contracts.tournament import ValidationRun
from btcbot.core.time import utc_now
from btcbot.storage.backtest_repo import BacktestRepository
from btcbot.storage.strategy_repo import StrategyRepository
from btcbot.strategies.catalog import STRATEGIES
from btcbot.tournament.governance import GovernanceError, Registry


def record(
    repo: BacktestRepository, store: StrategyRepository, run: BacktestRun, cfg: AppConfig
) -> dict[str, str]:
    """Hand the verdicts of a run to the register. Only PASS and FAIL are evidence; evidence
    about other settings than those in ``cfg`` is refused."""
    registry, out = Registry(store), {}
    tested = {s.strategy_id for s in run.strategies}
    for cls in STRATEGIES:
        if cls.id in tested:
            registry.register(cls(cfg))
    for s in run.strategies:
        use = repo.holdout(s.strategy_id, s.strategy_version, s.parameter_hash)
        verdicts = [*s.verdicts, *([use.verdict] if use else [])]
        # Passed stages first: the first failure closes the version.
        known = {x.run_id for x in store.validations(s.strategy_id, s.strategy_version)}
        judged = [
            v
            for v in verdicts
            if v.outcome in (Outcome.PASS, Outcome.FAIL)
            and f"{run.run_id} {s.strategy_id} {v.stage.value}" not in known
        ]
        status = "nothing to record"
        for v in sorted(judged, key=lambda v: v.outcome is Outcome.FAIL):
            try:
                status = registry.record_validation(
                    ValidationRun(
                        run_id=f"{run.run_id} {s.strategy_id} {v.stage.value}",
                        stage=v.stage,
                        strategy_id=s.strategy_id,
                        strategy_version=s.strategy_version,
                        parameter_hash=s.parameter_hash,
                        passed=v.outcome is Outcome.PASS,
                        finished_at=utc_now(),
                        summary=v.reason,
                    )
                ).status.value
            except GovernanceError as e:
                status = str(e)
                break
        out[f"{s.strategy_id} {s.strategy_version}"] = status
    return out
