"""Research, backtest and strategy-governance contracts."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from btcbot.contracts.analysis import RegimeLabel
from btcbot.contracts.common import (
    Contract,
    Direction,
    FinDecimal,
    NonEmptyStr,
    NonNegativeDecimal,
    PositiveDecimal,
    Symbol,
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


class BacktestTrade(Contract):
    """One closed position of a simulated account. ``net_r`` = net result / initial risk."""

    position_id: NonEmptyStr
    strategy_id: NonEmptyStr
    strategy_version: NonEmptyStr
    symbol: Symbol
    direction: Direction
    regime: RegimeLabel
    setup_id: NonEmptyStr
    signal_at: UtcDatetime
    opened_at: UtcDatetime
    closed_at: UtcDatetime
    entry_price: PositiveDecimal
    initial_stop: PositiveDecimal
    quantity: PositiveDecimal
    notional: PositiveDecimal
    equity_before: PositiveDecimal
    risk_tier: NonEmptyStr
    limited_by: NonEmptyStr
    exits: tuple[NonEmptyStr, ...]
    gross_pnl: FinDecimal  # at the reference prices, before any cost
    fees: NonNegativeDecimal
    slippage: NonNegativeDecimal
    funding: FinDecimal  # positive = paid
    net_pnl: FinDecimal
    net_r: FinDecimal
    missing_funding: int = Field(ge=0)
    data_gaps: int = Field(ge=0)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not self.signal_at <= self.opened_at <= self.closed_at:
            raise ValueError("signal, entry and exit must be in order of time")
        net = self.gross_pnl - self.fees - self.slippage - self.funding
        if abs(net - self.net_pnl) > Decimal("1e-6"):
            raise ValueError("net_pnl must equal gross_pnl - fees - slippage - funding")
        return self


class Slice(Contract):
    """A part of the trades: one coin, direction, regime or month."""

    trades: int = Field(ge=1)
    net_pnl: FinDecimal
    win_rate: float = Field(ge=0, le=1)
    average_r: float


class EquityPoint(Contract):
    """The account at the end of a UTC day, and the deepest drawdown within it."""

    day: date
    equity: FinDecimal
    drawdown_pct: float = Field(ge=0, le=100)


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
    open_at_end: int = Field(default=0, ge=0)  # valued at the last price, not counted as trades
    total_trades: int = Field(ge=0)
    winning_trades: int = Field(ge=0)
    losing_trades: int = Field(ge=0)
    max_drawdown_pct: float = Field(ge=0, le=100)
    profit_factor: float | None = Field(default=None, ge=0)
    win_rate: float | None = Field(default=None, ge=0, le=1)
    average_win: float | None = None
    average_loss: float | None = None  # negative
    expectancy: float | None = None  # USDT per trade
    expectancy_r: float | None = None  # = average R, net
    expectancy_low: float | None = None  # confidence interval of expectancy_r
    expectancy_high: float | None = None
    sharpe: float | None = None
    sortino: float | None = None
    calmar: float | None = None
    intrabar_assumption: Literal["STOP_FIRST", "TICK_SEQUENCED"]
    by_direction: dict[str, Slice] = Field(default_factory=dict)
    by_symbol: dict[str, Slice] = Field(default_factory=dict)
    by_regime: dict[str, Slice] = Field(default_factory=dict)
    by_month: dict[str, Slice] = Field(default_factory=dict)
    refusals: dict[str, int] = Field(default_factory=dict)  # why signals gave no trade
    missing_funding: int = Field(default=0, ge=0)
    data_limitations: tuple[str, ...] = ()

    @property
    def return_pct(self) -> float:
        return float(self.net_pnl / self.starting_balance) * 100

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


class Outcome(StrEnum):
    PASS = "PASS"  # noqa: S105 - an outcome, not a password
    FAIL = "FAIL"
    INCONCLUSIVE = "INCONCLUSIVE"  # not enough trades: nothing is shown, good or bad
    NOT_RUN = "NOT_RUN"


class Sample(Contract):
    """Closed trades of one group, net and in R, with the interval of the average."""

    trades: int = Field(ge=0)
    average_r: float | None = None
    low: float | None = None
    high: float | None = None


class StageVerdict(Contract):
    stage: ValidationStage
    outcome: Outcome
    reason: NonEmptyStr


class Fold(Contract):
    """One step of the walk-forward test. The parameter set is chosen before the test starts."""

    train_start: UtcDatetime
    validation_start: UtcDatetime
    test_start: UtcDatetime
    test_end: UtcDatetime
    chosen: NonEmptyStr
    train: Sample  # of the chosen set
    validation: Sample
    test: Sample
    standard_test: Sample  # the standard parameters in the same test period

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not self.train_start < self.validation_start < self.test_start < self.test_end:
            raise ValueError("training, validation and test must follow each other")
        return self


class WalkForward(Contract):
    folds: tuple[Fold, ...]
    chosen: Sample  # all test periods together
    standard: Sample
    windows_positive: float | None = Field(default=None, ge=0, le=1)  # of those with trades
    efficiency: float | None = None  # average in test / average in training


class MonteCarloSummary(Contract):
    runs: int = Field(ge=1)
    median_drawdown_pct: float = Field(ge=0, le=100)
    drawdown_95_pct: float = Field(ge=0, le=100)
    ruin_probability: float = Field(ge=0, le=1)
    loss_probability: float = Field(ge=0, le=1)
    end_low: float = Field(ge=0)  # final balance / start: 5th percentile
    end_median: float = Field(ge=0)
    end_high: float = Field(ge=0)


class StrategyStudy(Contract):
    """Everything measured about one strategy version on the development period."""

    strategy_id: NonEmptyStr
    strategy_version: NonEmptyStr
    parameter_hash: NonEmptyStr
    signals: int = Field(ge=0)  # different setups
    standard: BacktestResult
    costs: dict[str, BacktestResult]  # the same signals with dearer trading
    limit_entry: BacktestResult  # the same signals with limit orders that may not fill
    adverse_funding: Sample
    regimes: dict[str, Sample]
    variants: dict[str, Sample]  # neighbours of the standard parameters
    walk_forward: WalkForward
    overfit_probability: float | None = Field(default=None, ge=0, le=1)
    deflated_sharpe: float | None = Field(default=None, ge=0, le=1)
    monte_carlo: MonteCarloSummary | None = None
    verdicts: tuple[StageVerdict, ...]


class Coverage(Contract):
    """How much of the 5M history of a coin is stored, and from which source."""

    first: UtcDatetime
    last: UtcDatetime
    bars: int = Field(ge=0)
    missing_bars: int = Field(ge=0)
    longest_gap_minutes: int = Field(ge=0)
    sources: dict[str, int]
    funding_rates: int = Field(ge=0)


class BacktestRun(Contract):
    """One complete study. The same code, data and settings give the same run."""

    run_id: NonEmptyStr
    symbols: tuple[Symbol, ...] = Field(min_length=1)
    period_start: UtcDatetime
    period_end: UtcDatetime  # end of development = start of the final test period
    data_end: UtcDatetime
    evaluations: int = Field(ge=0)
    errors: dict[str, int] = Field(default_factory=dict)
    coverage: dict[str, Coverage]
    strategies: tuple[StrategyStudy, ...]
    portfolio: BacktestResult  # all strategies on one account
    limitations: tuple[NonEmptyStr, ...]


class HoldoutUse(Contract):
    """The final test of one version. Once per version: looking twice makes it training data."""

    run_id: NonEmptyStr
    strategy_id: NonEmptyStr
    strategy_version: NonEmptyStr
    parameter_hash: NonEmptyStr
    period_start: UtcDatetime
    period_end: UtcDatetime
    earlier_uses: int = Field(ge=0)  # of an overlapping period, by any strategy version
    result: BacktestResult
    verdict: StageVerdict
