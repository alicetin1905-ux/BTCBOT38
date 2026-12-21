"""Versioned promotion governance (spec §15, §19, RULE 4).

A strategy version becomes APPROVED only when a person approves it after all eight
validation stages passed, each with evidence for exactly these parameters. No code path
approves by itself: not a leaderboard, not a recent profit, not the committee. Losing an
approval is automatic: one failed validation is enough. Nothing here touches risk limits.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from btcbot.contracts.research import StageResult, StrategyStatus, StrategyVersion, ValidationStage
from btcbot.contracts.tournament import ValidationRun
from btcbot.core.time import utc_now
from btcbot.storage.strategy_repo import StrategyRepository
from btcbot.strategies.base import Strategy

_FINAL = frozenset({StrategyStatus.REJECTED, StrategyStatus.RETIRED})


class GovernanceError(RuntimeError):
    pass


class Registry:
    def __init__(self, repo: StrategyRepository, clock: Callable[[], datetime] = utc_now) -> None:
        self._repo, self._clock = repo, clock

    def register(self, s: Strategy) -> StrategyVersion:
        """Record this version once. The same version with other parameters is refused."""
        if s.without:
            raise GovernanceError("only the complete strategy can be registered")
        known = self._repo.version(s.id, s.version)
        if known is None:
            now = self._clock()
            body = {"hypothesis": s.hypothesis, "parameters": s.parameters()}
            self._repo.add_version(s.id, s.version, s.parameter_hash(), now, body)
            self._repo.add_status(
                s.id, s.version, StrategyStatus.RESEARCH, now, "registry", "new version"
            )
        elif known[0] != s.parameter_hash():
            raise GovernanceError(
                f"{s.id} {s.version} is registered with other parameters: give it a new version"
            )
        found = self.get(s.id, s.version)
        assert found is not None
        return found

    def get(self, strategy_id: str, version: str) -> StrategyVersion | None:
        row = self._repo.version(strategy_id, version)
        if row is None:
            return None
        status, at, by, _ = self._repo.status_history(strategy_id, version)[0]
        approved = status is StrategyStatus.APPROVED
        return StrategyVersion(
            strategy_id=strategy_id,
            version=version,
            hypothesis=row[2]["hypothesis"],
            parameters=row[2]["parameters"],
            parameter_hash=row[0],
            created_at=row[1],
            status=status,
            stage_results=self._stages(strategy_id, version),
            approved_by=by if approved else None,
            approved_at=at if approved else None,
        )

    def all(self) -> list[StrategyVersion]:
        found = (self.get(k, v) for k, v in self._repo.versions())
        return [x for x in found if x is not None]

    def _stages(self, strategy_id: str, version: str) -> tuple[StageResult, ...]:
        """The latest result of each stage."""
        latest = {r.stage: r for r in self._repo.validations(strategy_id, version)}
        return tuple(
            StageResult(
                stage=stage,
                passed=latest[stage].passed,
                evidence_ref=latest[stage].run_id,
                evaluated_at=latest[stage].finished_at,
            )
            for stage in ValidationStage
            if stage in latest
        )

    # ------------------------------------------------------------ transitions
    def record_validation(self, run: ValidationRun) -> StrategyVersion:
        """Store evidence. A tournament replay is not a stage, so it cannot be evidence."""
        v = self._existing(run.strategy_id, run.strategy_version)
        if run.parameter_hash != v.parameter_hash:
            raise GovernanceError("this evidence is about other parameters")
        if v.status in _FINAL:
            raise GovernanceError(f"this version is {v.status.value}")
        self._repo.add_validation(run)
        if not run.passed:
            self._set(v, StrategyStatus.REJECTED, "validation", f"{run.stage.value} failed")
        elif v.status is StrategyStatus.RESEARCH:
            self._set(v, StrategyStatus.IN_VALIDATION, "validation", f"{run.stage.value} passed")
        return self._existing(run.strategy_id, run.strategy_version)

    def approve(self, strategy_id: str, version: str, by: str) -> StrategyVersion:
        """Called for a person, after their explicit confirmation. Replaces the version
        that was approved before."""
        v = self._existing(strategy_id, version)
        if v.status is not StrategyStatus.IN_VALIDATION:
            raise GovernanceError(f"cannot approve a version that is {v.status.value}")
        passed = {r.stage for r in v.stage_results if r.passed}
        missing = [s.value for s in ValidationStage if s not in passed]
        if missing:
            raise GovernanceError(f"validation stages not passed: {', '.join(missing)}")
        if not by.strip():
            raise GovernanceError("an approval needs the name of the person")
        for other in self.all():
            if other.strategy_id == strategy_id and other.status is StrategyStatus.APPROVED:
                self._set(other, StrategyStatus.RETIRED, by.strip(), f"replaced by {version}")
        self._set(v, StrategyStatus.APPROVED, by.strip(), "all validation stages passed")
        return self._existing(strategy_id, version)

    def retire(self, strategy_id: str, version: str, by: str, reason: str) -> StrategyVersion:
        v = self._existing(strategy_id, version)
        if v.status in _FINAL:
            raise GovernanceError(f"this version is already {v.status.value}")
        self._set(v, StrategyStatus.RETIRED, by, reason)
        return self._existing(strategy_id, version)

    def active(self, s: Strategy) -> bool:
        """Approved, complete, and with exactly the approved parameters."""
        v = self.get(s.id, s.version)
        return (
            v is not None
            and v.status is StrategyStatus.APPROVED
            and not s.without
            and v.parameter_hash == s.parameter_hash()
        )

    # -------------------------------------------------------------- internals
    def _existing(self, strategy_id: str, version: str) -> StrategyVersion:
        v = self.get(strategy_id, version)
        if v is None:
            raise GovernanceError(f"unknown strategy version {strategy_id} {version}")
        return v

    def _set(self, v: StrategyVersion, status: StrategyStatus, by: str, reason: str) -> None:
        self._repo.add_status(v.strategy_id, v.version, status, self._clock(), by, reason)
