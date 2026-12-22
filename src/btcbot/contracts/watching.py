"""A strategy that is followed on live prices without any trade. Hypothetical results only."""

from __future__ import annotations

from typing import Self

from pydantic import Field, model_validator

from btcbot.contracts.analysis import BTCInfluenceAssessment
from btcbot.contracts.common import Contract, NonEmptyStr, Symbol, UtcDatetime
from btcbot.contracts.research import BacktestResult, BacktestTrade
from btcbot.contracts.trading import PaperPosition, StrategySignal


class Watch(Contract):
    """What is followed, and from when. Another version, setting or coin is another watch."""

    watch_id: NonEmptyStr
    strategy_id: NonEmptyStr
    strategy_version: NonEmptyStr
    parameter_hash: NonEmptyStr
    rules_hash: NonEmptyStr  # everything else that can change a result: limits, costs, coins
    symbols: tuple[Symbol, ...] = Field(min_length=1)
    started_at: UtcDatetime


class WatchedSignal(Contract):
    signal: StrategySignal
    btc: BTCInfluenceAssessment | None


class WatchPeriod(Contract):
    """Every 5M close in (start, end] was judged once, with the candles known then."""

    watch_id: NonEmptyStr
    start: UtcDatetime
    end: UtcDatetime
    judged_at: UtcDatetime
    evaluations: int = Field(ge=0)
    errors: dict[str, int] = Field(default_factory=dict)
    missing_bars: int = Field(ge=0)  # bars that did not come within the waiting time
    code: NonEmptyStr  # hash of the source that gave the signals

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.end <= self.start:
            raise ValueError("a period ends after it starts")
        return self


class WatchResult(Contract):
    """What the signals so far would have done on an account of their own."""

    watch_id: NonEmptyStr
    until: UtcDatetime
    calculated_at: UtcDatetime
    result: BacktestResult
    average_without_best_5: float | None = None
    trades: tuple[BacktestTrade, ...] = ()
    open_positions: tuple[PaperPosition, ...] = ()
