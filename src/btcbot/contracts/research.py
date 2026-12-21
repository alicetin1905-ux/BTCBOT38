"""Research, backtest and strategy-governance contracts."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from btcbot.contracts.common import (
    Contract,
    FinDecimal,
    NonEmptyStr,
    NonNegativeDecimal,
    PositiveDecimal,
    UtcDatetime,
)


class ValidationStage(StrEnum):
    """Every stage must pass before a strategy version may be APPROVED."""

    BACKTEST = "BACKTEST"
    WALK_FORWARD = "WALK_FORWARD"
    OUT_OF_SAMPLE = "OUT_OF_SAMPLE"
    COST_SENSITIVITY = "COST_SENSITIVITY"
    MONTE_CARLO = "MONTE_CARLO"
    SAMPLE_SIZE = "SAMPLE_SIZE"
    REGIME_ANALYSIS = "REGIME_ANALYSIS"
    PAPER_TRADING = "PAPER_TRADING"


class StrategyStatus(StrEnum):
    RESEARCH = "RESEARCH"
    IN_VALIDATION = "IN_VALIDATION"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    RETIRED = "RETIRED"


class StageResult(Contract):
    stage: ValidationStage
    passed: bool
    evidence_ref: NonEmptyStr  # e.g. backtest run_id or report path
    evaluated_at: UtcDatetime


class StrategyVersion(Contract):
    strategy_id: NonEmptyStr
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    hypothesis: NonEmptyStr
    parameters: dict[str, Any]
    parameter_hash: NonEmptyStr
    created_at: UtcDatetime
    status: StrategyStatus
    stage_results: tuple[StageResult, ...] = ()
    approved_by: str | None = None  # a human, never an AI agent
    approved_at: UtcDatetime | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.status is StrategyStatus.APPROVED:
            passed = {r.stage for r in self.stage_results if r.passed}
            missing = set(ValidationStage) - passed
            if missing:
                raise ValueError(f"cannot approve: validation stages not passed: {sorted(missing)}")
            if not self.approved_by or self.approved_at is None:
                raise ValueError("approval requires approved_by and approved_at")
        return self


class BacktestSegment(StrEnum):
    FULL = "FULL"
    TRAINING = "TRAINING"
    VALIDATION = "VALIDATION"
    OUT_OF_SAMPLE = "OUT_OF_SAMPLE"


class BacktestResult(Contract):
    run_id: NonEmptyStr
    strategy_id: NonEmptyStr
    strategy_version: NonEmptyStr
    config_fingerprint: NonEmptyStr
    data_snapshot_id: NonEmptyStr
    code_version: NonEmptyStr
    segment: BacktestSegment
    period_start: UtcDatetime
    period_end: UtcDatetime
    starting_balance: PositiveDecimal
    ending_balance: FinDecimal
    gross_pnl: FinDecimal
    fees: NonNegativeDecimal
    funding: FinDecimal  # positive = net paid
    slippage: NonNegativeDecimal
    net_pnl: FinDecimal
    total_trades: int = Field(ge=0)
    winning_trades: int = Field(ge=0)
    losing_trades: int = Field(ge=0)
    max_drawdown_pct: float = Field(ge=0, le=100)
    profit_factor: float | None = Field(default=None, ge=0)
    expectancy_r: float | None = None
    sharpe: float | None = None
    sortino: float | None = None
    calmar: float | None = None
    intrabar_assumption: Literal["STOP_FIRST", "TICK_SEQUENCED"]
    data_limitations: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.period_end <= self.period_start:
            raise ValueError("period_end must be after period_start")
        if self.winning_trades + self.losing_trades > self.total_trades:
            raise ValueError("wins + losses exceed total trades")
        tol = Decimal("1e-6")
        expected_net = self.gross_pnl - self.fees - self.funding - self.slippage
        if abs(self.net_pnl - expected_net) > tol:
            raise ValueError("net_pnl must equal gross_pnl - fees - funding - slippage")
        if abs(self.ending_balance - (self.starting_balance + self.net_pnl)) > tol:
            raise ValueError("ending_balance must equal starting_balance + net_pnl")
        return self
