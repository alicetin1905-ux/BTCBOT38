"""Trade memory: what was known and decided, and separately what happened afterwards.

A ``DecisionRecord`` holds only information from before the decision. What followed is an
``Outcome``, stored later and in another place. A good decision can lose and a bad one can win.
"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Any, Self

from pydantic import Field, model_validator

from btcbot.contracts.analysis import RegimeLabel
from btcbot.contracts.common import (
    Bias,
    Contract,
    Direction,
    FinDecimal,
    NonEmptyStr,
    PositiveDecimal,
    Score,
    Symbol,
    UnitInterval,
    UtcDatetime,
    check_bracket,
)


def digest(content: Any) -> str:
    text = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


class DecisionKind(StrEnum):
    TRADE = "TRADE"  # approved: an entry order was placed
    REJECTED = "REJECTED"  # a concrete trade that was refused
    NO_TRADE = "NO_TRADE"  # there was no concrete trade


class Gate(StrEnum):
    """Who stopped it: the first of these that said no."""

    COMMITTEE = "COMMITTEE"
    TRADING_LOOP = "TRADING_LOOP"  # the market had changed when the committee was ready
    SUPERVISOR = "SUPERVISOR"
    RISK_ENGINE = "RISK_ENGINE"


class Fact(Contract):
    """One piece of information, as it was at ``as_of``. ``payload`` is JSON."""

    name: NonEmptyStr
    as_of: UtcDatetime
    payload: NonEmptyStr

    def value(self) -> Any:
        return json.loads(self.payload)


class SetupFeatures(Contract):
    """The market at the decision, to look up comparable ones. ``None`` = not known."""

    regime: RegimeLabel | None = None
    trend_4h: Bias | None = None
    rsi: float | None = None  # 15M
    relative_volume: float | None = None  # 15M
    atr_pct: float | None = None  # 1H, volatility
    btc_score: float | None = None
    spread_bps: float | None = None  # liquidity; does not exist for history
    room_r: float | None = None
    stop_atr: float | None = None


#: The numeric features, in a fixed order.
NUMERIC = ("rsi", "relative_volume", "atr_pct", "btc_score", "spread_bps", "room_r", "stop_atr")


class DecisionRecord(Contract):
    """One decision with everything it was based on. ``record_id`` is the hash of the content."""

    record_id: NonEmptyStr
    source: NonEmptyStr  # "PAPER", or "STUDY <run id>" for simulated history
    subject: NonEmptyStr  # the proposal, committee decision or setup it is about
    kind: DecisionKind
    symbol: Symbol
    as_of: UtcDatetime
    strategy_id: str | None = None
    strategy_version: str | None = None
    setup_id: str | None = None
    direction: Direction | None = None
    entry_price: PositiveDecimal | None = None
    stop_loss: PositiveDecimal | None = None
    take_profits: tuple[PositiveDecimal, ...] = ()
    stopped_by: Gate | None = None
    reasons: tuple[NonEmptyStr, ...] = ()
    disagreements: tuple[NonEmptyStr, ...] = ()
    waived: tuple[NonEmptyStr, ...] = ()  # checks without information
    committee_score: Score | None = None
    features: SetupFeatures
    facts: tuple[Fact, ...] = Field(min_length=1)
    code_version: NonEmptyStr
    config_fingerprint: NonEmptyStr

    @staticmethod
    def build(**content: Any) -> DecisionRecord:
        draft = DecisionRecord.model_construct(record_id="", **content)
        body = draft.model_dump(mode="json", exclude={"record_id"})
        return DecisionRecord(record_id=digest(body), **content)

    def fact(self, name: str) -> Fact | None:
        return next((f for f in self.facts if f.name == name), None)

    @property
    def complete(self) -> bool:
        """Decided with all information that the rules ask for. Says nothing about the result."""
        return not self.waived

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.record_id != digest(self.model_dump(mode="json", exclude={"record_id"})):
            raise ValueError("record_id does not match the content")
        late = [f.name for f in self.facts if f.as_of > self.as_of]
        if late:
            raise ValueError(f"not known at the decision: {', '.join(late)}")
        names = [f.name for f in self.facts]
        if len(names) != len(set(names)):
            raise ValueError("one fact per name")
        traded = self.kind is DecisionKind.TRADE
        if traded is (self.stopped_by is not None) or traded is bool(self.reasons):
            raise ValueError("a decision against a trade says who stopped it and why")
        concrete = (self.strategy_id, self.direction, self.entry_price, self.stop_loss)
        if self.kind is DecisionKind.NO_TRADE:
            if any(x is not None for x in concrete) or self.take_profits:
                raise ValueError("NO_TRADE has no levels")
            return self
        if any(x is None for x in concrete) or len(self.take_profits) != 3 or not self.setup_id:
            raise ValueError("a concrete trade has a strategy, a setup and all levels")
        assert self.direction is not None
        assert self.entry_price is not None
        assert self.stop_loss is not None
        check_bracket(self.direction, self.entry_price, self.stop_loss, self.take_profits)
        return self


class Alternative(StrEnum):
    """What could have been done instead. The rules are fixed; none looks at later prices."""

    AS_SIGNALLED = "AS_SIGNALLED"  # the reference
    SMALL_PULLBACK = "SMALL_PULLBACK"  # wait for a price 0.25 R better
    DEEP_PULLBACK = "DEEP_PULLBACK"  # wait for a price 0.5 R better
    SECOND_CONFIRMATION = "SECOND_CONFIRMATION"  # wait for one more 5M close in the direction
    TIGHT_STOP = "TIGHT_STOP"  # 0.75 of the distance
    WIDE_STOP = "WIDE_STOP"  # 1.5 times the distance: another trade, not a moved stop
    NEAR_TARGETS = "NEAR_TARGETS"  # at 1, 1.5 and 2 R
    FAR_TARGETS = "FAR_TARGETS"  # at 2, 4 and 6 R
    OPPOSITE = "OPPOSITE"  # the other direction with the same distances
    NO_TRADE = "NO_TRADE"


class EntryRule(StrEnum):
    NEXT_OPEN = "NEXT_OPEN"
    AFTER_PULLBACK = "AFTER_PULLBACK"  # after a close at or below the entry price
    AFTER_CONFIRMATION = "AFTER_CONFIRMATION"


class Plan(Contract):
    """An alternative with its levels, made from the record alone."""

    record_id: NonEmptyStr
    alternative: Alternative
    direction: Direction
    rule: EntryRule
    wait_bars: int = Field(ge=0)  # of 5M, for the entry
    entry_price: PositiveDecimal
    stop_loss: PositiveDecimal
    take_profits: tuple[PositiveDecimal, PositiveDecimal, PositiveDecimal]

    @model_validator(mode="after")
    def _check(self) -> Self:
        check_bracket(self.direction, self.entry_price, self.stop_loss, self.take_profits)
        return self


class Outcome(Contract):
    """What followed. Known only at ``known_at``: before that moment it may not be used."""

    record_id: NonEmptyStr
    alternative: Alternative | None  # None: the result of the simulated account itself
    known_at: UtcDatetime
    filled: bool  # False: the plan never entered, result 0
    net_r: FinDecimal
    detail: NonEmptyStr

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not self.filled and self.net_r != 0:
            raise ValueError("without an entry there is no result")
        return self


class Analogues(Contract):
    """Earlier comparable setups whose result was known at ``as_of``."""

    as_of: UtcDatetime
    strategy_id: NonEmptyStr
    strategy_version: NonEmptyStr  # results of other versions do not count
    direction: Direction
    regime: RegimeLabel
    found: int = Field(ge=0)  # close enough to compare
    candidates: int = Field(ge=0)  # same strategy, direction and regime
    sufficient: bool
    average_r: float | None = None  # only with a sufficient sample
    low: float | None = None
    high: float | None = None
    win_rate: UnitInterval | None = None
    compared_on: tuple[NonEmptyStr, ...] = ()
    sources: dict[str, int] = Field(default_factory=dict)
    nearest: tuple[NonEmptyStr, ...] = ()  # record ids, closest first
    limitations: tuple[NonEmptyStr, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.sufficient != (self.average_r is not None and self.win_rate is not None):
            raise ValueError("an average if and only if the sample is sufficient")
        return self


class CalibrationStatus(StrEnum):
    INSUFFICIENT_SAMPLE = "INSUFFICIENT_SAMPLE"
    NOT_CALIBRATED = "NOT_CALIBRATED"
    CALIBRATED = "CALIBRATED"  # only now a score may be called a probability


class CalibrationBin(Contract):
    trades: int = Field(ge=1)
    average_score: UnitInterval
    win_rate: UnitInterval
    low: UnitInterval  # interval of the win rate
    high: UnitInterval


class Calibration(Contract):
    """Does a score of 80 mean that 80% wins? Measured, never assumed."""

    as_of: UtcDatetime
    status: CalibrationStatus
    trades: int = Field(ge=0)
    bins: tuple[CalibrationBin, ...] = ()
    brier: float | None = Field(default=None, ge=0, le=1)
    brier_of_base_rate: float | None = Field(default=None, ge=0, le=1)
    log_loss: float | None = Field(default=None, ge=0)
    calibration_error: float | None = Field(default=None, ge=0, le=1)
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1)

    def probability(self, score: float) -> float | None:
        """The chance of a win for this score, or None: then it is not a probability."""
        return score / 100 if self.status is CalibrationStatus.CALIBRATED else None


class Lesson(Contract):
    """The average difference between an alternative and the trade as signalled."""

    alternative: Alternative
    trades: int = Field(ge=0)
    difference_r: float | None = None
    low: float | None = None
    high: float | None = None
    verdict: NonEmptyStr  # HELPS, HARMS, NO_EVIDENCE or INSUFFICIENT_SAMPLE
