"""Strategy tournament contracts: journals in R, performance, ablation and evidence.

R = result divided by the initial risk of the same trade. The tournament has no money
amounts, because only the Risk Engine may size a position.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Self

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
    check_bracket,
)
from btcbot.contracts.research import ValidationStage

_TOL = Decimal("1e-12")


class ExitKind(StrEnum):
    STOP = "STOP"
    TP1 = "TP1"
    TP2 = "TP2"
    TP3 = "TP3"


class PartialExit(Contract):
    kind: ExitKind
    at: UtcDatetime  # close of the bar in which it happened
    price: PositiveDecimal  # before slippage
    fraction: Decimal = Field(gt=0, le=1)  # of the original position


class SignalTrade(Contract):
    """One signal followed through on closed candles. Not a paper trade: no size, no account."""

    strategy_id: NonEmptyStr
    strategy_version: NonEmptyStr
    symbol: Symbol
    direction: Direction
    setup_id: NonEmptyStr
    snapshot_id: NonEmptyStr
    regime: RegimeLabel
    signal_at: UtcDatetime
    opened_at: UtcDatetime
    closed_at: UtcDatetime | None  # None: still open when the data ended
    entry_price: PositiveDecimal  # before slippage
    fill_price: PositiveDecimal  # after slippage
    initial_stop: PositiveDecimal
    take_profits: tuple[PositiveDecimal, PositiveDecimal, PositiveDecimal]
    exits: tuple[PartialExit, ...]
    gross_r: FinDecimal
    fees_r: NonNegativeDecimal
    slippage_r: NonNegativeDecimal
    funding_r: FinDecimal  # positive = paid
    net_r: FinDecimal
    missing_funding: int = Field(ge=0)  # funding moments without a known rate

    @model_validator(mode="after")
    def _check(self) -> Self:
        check_bracket(self.direction, self.fill_price, self.initial_stop, self.take_profits)
        done = sum((e.fraction for e in self.exits), Decimal(0))
        if (self.closed_at is not None) != (done == 1) or done > 1:
            raise ValueError("a closed trade has left the whole position, an open one has not")
        if not self.signal_at <= self.opened_at:
            raise ValueError("a trade cannot open before its signal")
        times = [self.opened_at, *(e.at for e in self.exits)]
        if times != sorted(times) or (self.closed_at is not None and times[-1] != self.closed_at):
            raise ValueError("exits must be in order of time")
        net = self.gross_r - self.fees_r - self.slippage_r - self.funding_r
        if abs(self.net_r - net) > _TOL:
            raise ValueError("net_r must equal gross_r - fees_r - slippage_r - funding_r")
        return self


class Performance(Contract):
    """Figures of closed trades, in R. ``None`` = cannot be calculated; see ``notes``."""

    trades: int = Field(ge=0)
    sufficient: bool  # enough trades to rank or conclude anything
    net_r: FinDecimal
    gross_r: FinDecimal
    fees_r: FinDecimal
    slippage_r: FinDecimal
    funding_r: FinDecimal
    win_rate: float | None = Field(default=None, ge=0, le=1)
    average_r: float | None = None  # = expectancy per trade, net
    lower_bound_r: float | None = None  # lower confidence bound of the average
    upper_bound_r: float | None = None
    profit_factor: float | None = Field(default=None, ge=0)
    max_drawdown_r: float = Field(ge=0)
    sharpe_per_trade: float | None = None
    sortino_per_trade: float | None = None
    calmar: float | None = None
    profitable_months: float | None = Field(default=None, ge=0, le=1)
    notes: tuple[NonEmptyStr, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.trades == 0 and (self.sufficient or self.average_r is not None):
            raise ValueError("no trades, no performance")
        return self


class AblationVerdict(StrEnum):
    HELPS = "HELPS"
    HARMS = "HARMS"
    NO_EVIDENCE = "NO_EVIDENCE"  # measured, but the difference may be chance
    INSUFFICIENT_SAMPLE = "INSUFFICIENT_SAMPLE"
    NOT_MEASURABLE = "NOT_MEASURABLE"  # the data for this module does not exist
    NOT_APPLICABLE = "NOT_APPLICABLE"  # the strategy does not use it, or is nothing without it


class Ablation(Contract):
    module: NonEmptyStr
    verdict: AblationVerdict
    reason: NonEmptyStr
    without: Performance | None = None
    difference_r: float | None = None  # average with the module minus without it
    difference_low: float | None = None
    difference_high: float | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        v = AblationVerdict
        if self.verdict in (v.HELPS, v.HARMS, v.NO_EVIDENCE) and self.difference_low is None:
            raise ValueError("a measured verdict needs a measured difference")
        return self


class StrategyResult(Contract):
    strategy_id: NonEmptyStr
    strategy_version: NonEmptyStr
    parameter_hash: NonEmptyStr
    rank: int | None = Field(default=None, ge=1)  # only with a sufficient sample
    evaluations: int = Field(ge=0)
    signals: int = Field(ge=0)  # distinct setups that gave a signal
    not_filled: dict[str, int] = Field(default_factory=dict)  # why a signal gave no trade
    errors: int = Field(ge=0)  # the strategy failed: counted, and no trade
    refusals: dict[str, int] = Field(default_factory=dict)
    overall: Performance
    by_regime: dict[RegimeLabel, Performance] = Field(default_factory=dict)
    open_at_end: int = Field(ge=0)
    ablations: tuple[Ablation, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.rank is not None and not self.overall.sufficient:
            raise ValueError("a strategy without a sufficient sample has no rank")
        return self


#: The kind of a run that replays signals. It is deliberately not a validation stage.
SIGNAL_REPLAY = "SIGNAL_REPLAY"


class TournamentRun(Contract):
    """All strategies on the same data. ``run_id`` is the hash of the inputs."""

    run_id: NonEmptyStr
    code_version: NonEmptyStr
    config_fingerprint: NonEmptyStr
    symbols: tuple[Symbol, ...] = Field(min_length=1)
    period_start: UtcDatetime
    period_end: UtcDatetime
    data_digest: dict[str, str]
    without: tuple[NonEmptyStr, ...]  # checks switched off for every strategy
    costs: dict[str, str]
    results: tuple[StrategyResult, ...] = Field(min_length=1)
    limitations: tuple[NonEmptyStr, ...]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.period_end <= self.period_start:
            raise ValueError("period_end must be after period_start")
        ranks = sorted(r.rank for r in self.results if r.rank is not None)
        if ranks != list(range(1, len(ranks) + 1)):
            raise ValueError("ranks must be 1..n without gaps")
        return self


class ValidationRun(Contract):
    """Evidence for one validation stage of exactly one version and parameter set."""

    run_id: NonEmptyStr
    stage: ValidationStage
    strategy_id: NonEmptyStr
    strategy_version: NonEmptyStr
    parameter_hash: NonEmptyStr
    passed: bool
    finished_at: UtcDatetime
    summary: NonEmptyStr
