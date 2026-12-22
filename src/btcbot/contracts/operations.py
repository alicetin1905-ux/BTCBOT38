"""Contracts of the running system: what it last saw, its health, and the period reports."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Self

from pydantic import Field, model_validator

from btcbot.contracts.analysis import BTCStance, MicrostructureState, RegimeLabel
from btcbot.contracts.common import (
    Contract,
    FinDecimal,
    NonEmptyStr,
    NonNegativeDecimal,
    PositiveDecimal,
    Score,
    SignalAction,
    Symbol,
    UtcDatetime,
)
from btcbot.contracts.events import EventRestriction
from btcbot.contracts.trading import StrategySignal


# ------------------------------------------------------------ the live desk
class Heartbeat(Contract):
    """A running part says that it is alive. Silence is the message when it is not."""

    component: NonEmptyStr
    at: UtcDatetime
    started_at: UtcDatetime
    details: dict[str, int | str | bool | None] = Field(default_factory=dict)


class MarketSample(Contract):
    """One measurement of one coin. Empty = not received, never an old value."""

    symbol: Symbol
    at: UtcDatetime  # the start of a minute
    last_price: PositiveDecimal | None = None
    funding_rate: FinDecimal | None = None
    open_interest: NonNegativeDecimal | None = None
    turnover_24h: NonNegativeDecimal | None = None
    state: MicrostructureState = MicrostructureState.DATA_UNAVAILABLE
    quality_score: Score | None = None
    spread_bps: float | None = Field(default=None, ge=0)
    est_slippage_bps: float | None = Field(default=None, ge=0)
    imbalance: float | None = None
    reject_recommended: bool = False


class StrategyNote(Contract):
    """What one strategy said. ``signal`` only when it saw a trade."""

    strategy_id: NonEmptyStr
    strategy_version: NonEmptyStr
    action: SignalAction
    reason: NonEmptyStr
    approved: bool  # this version may give the committee candidates
    signal: StrategySignal | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.action is SignalAction.NO_TRADE) != (self.signal is None):
            raise ValueError("a signal if and only if the strategy saw a trade")
        return self


class CoinScan(Contract):
    """All strategies on one coin at one moment. It decides nothing."""

    symbol: Symbol
    as_of: UtcDatetime
    finished_at: UtcDatetime
    snapshot_id: str | None  # None: the scan failed
    price: float | None = Field(default=None, gt=0)
    regime: RegimeLabel | None = None  # 4H
    volatility_pct: float | None = Field(default=None, ge=0)  # 1H ATR, in percent of the price
    btc: dict[str, BTCStance] = Field(default_factory=dict)  # per direction
    btc_scores: dict[str, Score | None] = Field(default_factory=dict)
    event_restriction: EventRestriction | None = None
    event_score: Score | None = None
    microstructure: MicrostructureState | None = None
    notes: tuple[StrategyNote, ...] = ()
    candidates: tuple[NonEmptyStr, ...] = ()  # strategies that may go to the committee
    blockers: tuple[NonEmptyStr, ...] = ()
    error: NonEmptyStr | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.error is None) != (self.snapshot_id is not None):
            raise ValueError("a scan has a snapshot or an error")
        known = {n.strategy_id for n in self.notes if n.approved and n.signal is not None}
        if not set(self.candidates) <= known:
            raise ValueError("only a signal of an approved strategy can be a candidate")
        return self


class CandidateStage(StrEnum):
    """Where a candidate of the trading loop ended."""

    NOT_ASKED = "NOT_ASKED"  # stopped before the committee, so no question to a model
    UNANSWERED = "UNANSWERED"  # the committee could not decide; it may be asked again
    COMMITTEE = "COMMITTEE"  # the committee said no
    REFUSED = "REFUSED"  # by the supervisor or the Risk Engine
    PLACED = "PLACED"  # a simulated entry order was placed
    ERROR = "ERROR"  # something broke; there was no trade

    @property
    def judged(self) -> bool:
        """The same setup is not offered again."""
        return self in (CandidateStage.COMMITTEE, CandidateStage.REFUSED, CandidateStage.PLACED)


class CandidateOutcome(Contract):
    """One snapshot with candidates, and why it did or did not become a trade."""

    symbol: Symbol
    as_of: UtcDatetime  # of the snapshot
    finished_at: UtcDatetime
    snapshot_id: NonEmptyStr
    strategies: tuple[NonEmptyStr, ...] = Field(min_length=1)
    setups: tuple[NonEmptyStr, ...] = Field(min_length=1)
    stage: CandidateStage
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1)
    decision_id: str | None = None
    proposal_id: str | None = None


# ------------------------------------------------------------------ health
class CheckState(StrEnum):
    OK = "OK"
    WARNING = "WARNING"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"  # could not be checked; never counted as fine


class HealthCheck(Contract):
    name: NonEmptyStr
    state: CheckState
    detail: NonEmptyStr
    required: bool  # new entries need this check to be OK or WARNING


class SystemHealth(Contract):
    as_of: UtcDatetime
    checks: tuple[HealthCheck, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        names = [c.name for c in self.checks]
        if len(names) != len(set(names)):
            raise ValueError("every check appears once")
        return self

    @property
    def blocking(self) -> tuple[HealthCheck, ...]:
        """Why no new position may be opened. Open positions are always kept and followed."""
        return tuple(
            c
            for c in self.checks
            if c.required and c.state in (CheckState.FAILED, CheckState.UNKNOWN)
        )

    @property
    def entries_allowed(self) -> bool:
        return not self.blocking

    @property
    def state(self) -> CheckState:
        states = {c.state for c in self.checks}
        for s in (CheckState.FAILED, CheckState.UNKNOWN, CheckState.WARNING):
            if s in states:
                return s
        return CheckState.OK


# ----------------------------------------------------------------- reports
class PeriodKind(StrEnum):
    DAILY = "DAILY"
    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"


class SectionState(StrEnum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"  # some of it was not measured; the note says what
    NOTHING = "NOTHING"  # measured, and there was nothing
    MISSING = "MISSING"  # not measured: nothing can be said


class Basis(StrEnum):
    """Where figures come from. Results of different kinds are never added up."""

    PAPER = "PAPER"  # the simulated account on live data
    SIMULATION = "SIMULATION"  # backtest or study on stored history
    HYPOTHETICAL = "HYPOTHETICAL"  # trades that were never made
    OBSERVED = "OBSERVED"  # market data and decisions as they were stored


class ReportSection(Contract):
    key: NonEmptyStr
    title: NonEmptyStr
    state: SectionState
    basis: Basis
    note: str = ""
    data: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.state in (SectionState.PARTIAL, SectionState.MISSING) and not self.note:
            raise ValueError("incomplete data must be explained")
        return self


class PeriodReport(Contract):
    report_id: NonEmptyStr
    kind: PeriodKind
    label: NonEmptyStr  # "2026-12-21", "2026-W52", "2026-12"
    timezone: NonEmptyStr
    period_start: UtcDatetime
    period_end: UtcDatetime
    generated_at: UtcDatetime
    final: bool
    code_version: NonEmptyStr
    config_fingerprint: NonEmptyStr
    sections: tuple[ReportSection, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.period_end <= self.period_start:
            raise ValueError("a period ends after it starts")
        if self.final != (self.generated_at >= self.period_end):
            raise ValueError("a report is final if and only if its period has ended")
        return self
