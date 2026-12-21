"""Paper execution contracts: market steps, fills, the ledger and the daily risk state."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from btcbot.contracts.common import (
    Contract,
    FinDecimal,
    NonEmptyStr,
    NonNegativeDecimal,
    PositiveDecimal,
    Side,
    Symbol,
    UtcDatetime,
)
from btcbot.contracts.trading import OrderPurpose


class AccountKind(StrEnum):
    PAPER = "PAPER"  # simulated trades on current public data, with every check
    STUDY = "STUDY"  # simulated history; checks without data may be waived and are named


class MarketStep(Contract):
    """What a market did between ``start`` and ``end``: a closed bar, or seconds of trades.

    The same shape for history and live data, so both use the same execution code.
    """

    symbol: Symbol
    start: UtcDatetime
    end: UtcDatetime
    open: PositiveDecimal
    high: PositiveDecimal
    low: PositiveDecimal
    close: PositiveDecimal
    volume: NonNegativeDecimal  # in base currency
    slippage_bps: NonNegativeDecimal | None = None  # measured; the configured one is a minimum

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.end <= self.start:
            raise ValueError("a step must end after it starts")
        if self.high < max(self.open, self.close) or self.low > min(self.open, self.close):
            raise ValueError("high/low must bound open and close")
        return self


class Fill(Contract):
    fill_id: NonEmptyStr
    order_id: NonEmptyStr
    position_id: NonEmptyStr
    symbol: Symbol
    side: Side
    purpose: OrderPurpose
    at: UtcDatetime
    reference_price: PositiveDecimal  # before slippage
    price: PositiveDecimal
    quantity: PositiveDecimal
    fee: NonNegativeDecimal
    maker: bool
    slippage: NonNegativeDecimal  # in USDT, already in the price


class LedgerKind(StrEnum):
    START = "START"
    PNL = "PNL"
    FEE = "FEE"
    FUNDING = "FUNDING"


class LedgerEntry(Contract):
    """One cash movement. The wallet is the sum of all entries, nothing else."""

    entry_id: NonEmptyStr  # unique: the same event can never be booked twice
    at: UtcDatetime
    trading_day: date
    kind: LedgerKind
    amount: FinDecimal  # positive = received
    position_id: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.kind is LedgerKind.START) != (self.position_id is None):
            raise ValueError("every movement after the start belongs to a position")
        if self.kind is LedgerKind.FEE and self.amount > 0:
            raise ValueError("a fee is never received")
        return self


class DailyRiskState(Contract):
    """The Brussels trading day. Written to storage, so a restart cannot reset it."""

    trading_day: date
    start_of_day_equity: FinDecimal
    trades: int = Field(default=0, ge=0)
    locked_at: UtcDatetime | None = None
    lock_reason: str | None = None

    @property
    def locked(self) -> bool:
        return self.locked_at is not None


class PortfolioRisk(Contract):
    """Exposure of everything open and pending, for one moment. Amounts in USDT."""

    as_of: UtcDatetime
    equity: FinDecimal
    long_notional: NonNegativeDecimal
    short_notional: NonNegativeDecimal
    used_margin: NonNegativeDecimal
    open_risk: NonNegativeDecimal  # fall in equity if every stop is hit, with costs
    loss_budget_left: NonNegativeDecimal  # until the daily lock, before open risk
    largest_share: float = Field(ge=0, le=1)  # of the largest position in gross exposure
    stress_up: Decimal | None  # loss if BTC jumps, stops do not help; None = beta unknown
    stress_down: Decimal | None
    correlations: dict[str, float] = Field(default_factory=dict)  # "A B" -> correlation

    @property
    def net_notional(self) -> Decimal:
        return self.long_notional - self.short_notional
