"""The AI trial (D-154): an AI writes its own strategies and trades them on an account apart.

An experiment with paper money. Nothing here can approve a strategy, and nothing here is an
order of the normal paper account.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, model_validator

from btcbot.contracts.analysis import BTCInfluenceAssessment, RegimeLabel
from btcbot.contracts.common import (
    Contract,
    Direction,
    NonEmptyStr,
    PositiveDecimal,
    SignalAction,
    Symbol,
    Timeframe,
    UtcDatetime,
)
from btcbot.contracts.trading import StrategySignal
from btcbot.contracts.watching import WatchedSignal


class Trend(StrEnum):
    """The market of one coin, from the same 4H rules as everywhere else in the bot."""

    BULL = "BULL"
    BEAR = "BEAR"
    SIDEWAYS = "SIDEWAYS"

    @staticmethod
    def of(primary: RegimeLabel) -> Trend:
        return {
            RegimeLabel.BULL_TREND: Trend.BULL,
            RegimeLabel.BEAR_TREND: Trend.BEAR,
        }.get(primary, Trend.SIDEWAYS)


class Chart(StrEnum):
    """The candles a rule may use, in the words of the AI."""

    M30 = "30M"
    H1 = "1H"
    H4 = "4H"

    @property
    def timeframe(self) -> Timeframe:
        return {Chart.M30: Timeframe.M30, Chart.H1: Timeframe.H1, Chart.H4: Timeframe.H4}[self]


class Op(StrEnum):
    ABOVE = "above"
    BELOW = "below"
    CROSSES_ABOVE = "crosses_above"
    CROSSES_BELOW = "crosses_below"


class Condition(Contract):
    """``left op right``; both sides in the small language of ``trial.language``."""

    left: NonEmptyStr
    op: Op
    right: NonEmptyStr


RuleName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{2,39}$")]


class Rule(Contract):
    """One strategy as the AI wrote it. Code reads it; it is never run as a program."""

    name: RuleName
    trend: Trend
    direction: Direction
    chart: Chart
    conditions: tuple[Condition, ...] = Field(min_length=1, max_length=6)
    stop_atr: float = Field(ge=0.75, le=4.0)
    idea: str = Field(min_length=1, max_length=600)


class YearTest(Contract):
    year: int
    trades: int = Field(ge=0)
    average_r: float | None = None


class RuleTest(Contract):
    """What rules would have done on stored candles, on a new account in every year: a loss in
    one year must not leave too little money to test the next."""

    signals: int = Field(ge=0)
    trades: int = Field(ge=0)
    win_rate: float | None = None
    average_r: float | None = None
    without_best_5: float | None = None
    profit_factor: float | None = None
    net_pnl: float = 0.0  # of all years together
    max_drawdown_pct: float = 0.0  # the worst within a year
    years: tuple[YearTest, ...] = ()


class TestedRule(Contract):
    rule: Rule
    design: RuleTest  # on the candles the AI could see
    unseen: RuleTest | None = None  # on the newest candles, which it did not see
    without_cycle: RuleTest | None = None  # the same rule without the halving cycle, if it uses it
    without_clusters: RuleTest | None = None  # the same without the estimated liquidations
    kept: bool
    why: NonEmptyStr


#: 1: one year of candles. 2: every candle from 2020 on, the halving cycle, and stricter.
#: 3: also estimated liquidations.
METHOD = 3


class Playbook(Contract):
    """One set of strategies. A new one replaces it; the old one stays stored."""

    method: int = Field(default=1, ge=1)
    full_at: UtcDatetime | None = None  # when all trends were last written; None: at ``made_at``
    asked_for: tuple[Trend, ...] = tuple(Trend)  # the trends that were written this time
    tried: tuple[TestedRule, ...] = ()  # of the rounds that were not chosen

    playbook_id: NonEmptyStr
    trial_id: NonEmptyStr
    number: int = Field(ge=1)
    made_at: UtcDatetime
    model: NonEmptyStr
    coins: tuple[Symbol, ...] = Field(min_length=1)
    design_from: UtcDatetime
    design_until: UtcDatetime
    unseen_until: UtcDatetime
    rounds: int = Field(ge=1)  # how often it wrote rules that code could test
    chosen_round: int = Field(ge=1)
    summary: str
    observations: dict[str, dict[Trend, tuple[str, ...]]]  # what it read in the candles
    rules: tuple[TestedRule, ...]
    design_together: RuleTest  # the kept rules on one account
    unseen_together: RuleTest

    @property
    def kept(self) -> tuple[Rule, ...]:
        return tuple(r.rule for r in self.rules if r.kept)

    @property
    def all_written(self) -> datetime:
        return self.full_at or self.made_at

    @property
    def without(self) -> tuple[Trend, ...]:
        """The trends for which no strategy is used."""
        return tuple(t for t in Trend if all(r.trend is not t for r in self.kept))

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not self.design_from < self.design_until <= self.unseen_until <= self.made_at:
            raise ValueError("the design period, the unseen period and now follow each other")
        names = [r.rule.name for r in self.rules]
        if len(set(names)) != len(names):
            raise ValueError("a rule has a name of its own")
        return self


class Trial(Contract):
    """What is tried, and from when. Another limit, cost or coin is another trial."""

    trial_id: NonEmptyStr
    rules_hash: NonEmptyStr
    symbols: tuple[Symbol, ...] = Field(min_length=1)
    started_at: UtcDatetime


class AskedBecause(StrEnum):
    SIGNAL = "SIGNAL"  # a rule of the playbook gave a signal
    LOOK = "LOOK"  # the fixed moment to look for itself


class TrialOutcome(StrEnum):
    TRADE = "TRADE"
    NO_TRADE = "NO_TRADE"
    REJECTED = "REJECTED"  # the second reader refused every trade
    FULL = "FULL"  # not asked: its account may not open anything now; the rules still count
    UNAVAILABLE = "UNAVAILABLE"  # no usable answer: nothing counts, on neither account


class Pick(Contract):
    """A trade the AI wants. The stop distance comes from code."""

    symbol: Symbol
    direction: Direction
    rule: str | None  # the rule it follows; None: its own judgement
    price: PositiveDecimal  # the last close it saw
    stop_distance: PositiveDecimal
    confidence: int = Field(ge=0, le=100)
    reason: NonEmptyStr
    wrong_if: NonEmptyStr
    rejected: str | None = None  # why the second reader refused it


class TrialDecision(Contract):
    """One question to the AI and its answer. Never changed afterwards."""

    decision_id: NonEmptyStr
    trial_id: NonEmptyStr
    playbook_id: NonEmptyStr
    because: AskedBecause
    as_of: UtcDatetime  # the close; no later candle was shown
    answered_at: UtcDatetime
    enters_at: UtcDatetime  # the first 5M close after the answer
    coins: tuple[Symbol, ...] = Field(min_length=1)
    offered: tuple[WatchedSignal, ...] = ()  # what the rules said at ``as_of``
    outcome: TrialOutcome
    view: str = ""  # how the AI sees the market
    picks: tuple[Pick, ...] = ()
    problems: tuple[str, ...] = ()

    @property
    def wanted(self) -> tuple[Pick, ...]:
        return tuple(p for p in self.picks if p.rejected is None)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not self.as_of <= self.answered_at <= self.enters_at:
            raise ValueError("a trade starts after the answer, and the answer after the question")
        if (self.outcome is TrialOutcome.TRADE) != bool(self.wanted):
            raise ValueError("a trade if and only if a pick was not rejected")
        if len({p.symbol for p in self.picks}) != len(self.picks):
            raise ValueError("one trade per coin")
        if any(x.signal.as_of != self.as_of for x in self.offered):
            raise ValueError("a signal of another moment")
        return self


class TrialEntry(Contract):
    """A pick after the checks every strategy gets, at the first close after the answer.

    LONG or SHORT goes to the account of the trial, where the Risk Engine decides; NO_TRADE
    says why it did not get that far."""

    decision_id: NonEmptyStr
    signal: StrategySignal
    btc: BTCInfluenceAssessment | None

    @property
    def passed(self) -> bool:
        return self.signal.action is not SignalAction.NO_TRADE


class Side(StrEnum):
    """The accounts. Each has its own 2,000 USDT of paper money."""

    AI = "AI"
    RULES = "RULES"  # the same rules at the same moments, without the judgement of the AI
    PRACTICE = "PRACTICE"  # the AI has to choose a trade, also in doubt (D-180); from its first one
