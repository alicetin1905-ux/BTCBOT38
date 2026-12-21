"""Quantitative and contextual analysis contracts.

Lookahead guard: every structure carries the timestamp at which it became
*known* (confirmed/detected). Containers reject members known after ``as_of``.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from btcbot.contracts.common import (
    Bias,
    Contract,
    Direction,
    FinDecimal,
    NonEmptyStr,
    NonNegativeDecimal,
    PositiveDecimal,
    Score,
    SignedUnit,
    Symbol,
    Timeframe,
    UtcDatetime,
)


class RegimeLabel(StrEnum):
    BULL_TREND = "BULL_TREND"
    BEAR_TREND = "BEAR_TREND"
    RANGE = "RANGE"
    HIGH_VOLATILITY = "HIGH_VOLATILITY"
    LOW_VOLATILITY = "LOW_VOLATILITY"
    VOLATILITY_EXPANSION = "VOLATILITY_EXPANSION"
    VOLATILITY_CONTRACTION = "VOLATILITY_CONTRACTION"
    TREND_EXHAUSTION = "TREND_EXHAUSTION"
    EVENT_DRIVEN = "EVENT_DRIVEN"


class MarketRegime(Contract):
    symbol: Symbol
    timeframe: Timeframe
    as_of: UtcDatetime
    primary: RegimeLabel
    secondary: tuple[RegimeLabel, ...] = ()
    features: dict[str, float]  # the numeric evidence used (no single-indicator regimes)
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1)


class SwingKind(StrEnum):
    HIGH = "HIGH"
    LOW = "LOW"


class SwingPoint(Contract):
    kind: SwingKind
    price: PositiveDecimal
    pivot_open_time: UtcDatetime  # bar that forms the pivot
    confirmed_at: UtcDatetime  # close of the last confirmation bar
    label: str | None = None  # HH / HL / LH / LL relative to previous swing

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.confirmed_at <= self.pivot_open_time:
            raise ValueError("a swing cannot be confirmed before or at its own pivot bar")
        if self.label is not None and self.label not in {"HH", "HL", "LH", "LL", "EQH", "EQL"}:
            raise ValueError(f"unknown swing label {self.label!r}")
        return self


class StructureEventType(StrEnum):
    BOS = "BOS"
    CHOCH = "CHOCH"


class StructureEvent(Contract):
    type: StructureEventType
    direction: Bias
    level: PositiveDecimal
    detected_at: UtcDatetime


class MarketStructure(Contract):
    symbol: Symbol
    timeframe: Timeframe
    as_of: UtcDatetime
    swings: tuple[SwingPoint, ...]
    events: tuple[StructureEvent, ...] = ()
    trend_bias: Bias
    support_levels: tuple[PositiveDecimal, ...] = ()
    resistance_levels: tuple[PositiveDecimal, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        known: list[datetime] = [s.confirmed_at for s in self.swings]
        known += [e.detected_at for e in self.events]
        if any(t > self.as_of for t in known):
            raise ValueError("lookahead: structure contains items confirmed after as_of")
        return self


class LiquidityKind(StrEnum):
    BUY_SIDE_LIQUIDITY = "BUY_SIDE_LIQUIDITY"
    SELL_SIDE_LIQUIDITY = "SELL_SIDE_LIQUIDITY"
    EQUAL_HIGHS = "EQUAL_HIGHS"
    EQUAL_LOWS = "EQUAL_LOWS"
    LIQUIDITY_SWEEP = "LIQUIDITY_SWEEP"
    ORDER_BLOCK = "ORDER_BLOCK"
    FAIR_VALUE_GAP = "FAIR_VALUE_GAP"
    LIQUIDITY_POOL = "LIQUIDITY_POOL"
    PREMIUM_ZONE = "PREMIUM_ZONE"
    DISCOUNT_ZONE = "DISCOUNT_ZONE"


class ConfirmationStatus(StrEnum):
    UNCONFIRMED = "UNCONFIRMED"
    CONFIRMED = "CONFIRMED"
    INVALIDATED = "INVALIDATED"


class LiquidityLevel(Contract):
    symbol: Symbol
    kind: LiquidityKind
    timeframe: Timeframe
    price_low: PositiveDecimal
    price_high: PositiveDecimal  # equals price_low for a single level
    detected_at: UtcDatetime
    directional_context: Bias
    status: ConfirmationStatus
    rule_id: NonEmptyStr  # the explicit detection rule that produced it
    invalidation_rule: NonEmptyStr
    invalidation_price: PositiveDecimal | None = None
    invalidated_at: UtcDatetime | None = None

    @property
    def is_valid(self) -> bool:
        return self.status is not ConfirmationStatus.INVALIDATED

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.price_low > self.price_high:
            raise ValueError("price_low > price_high")
        if (self.invalidated_at is not None) != (self.status is ConfirmationStatus.INVALIDATED):
            raise ValueError("invalidated_at must be set iff status is INVALIDATED")
        if self.invalidated_at is not None and self.invalidated_at < self.detected_at:
            raise ValueError("cannot be invalidated before detection")
        return self


class MicrostructureState(StrEnum):
    BUY_PRESSURE = "BUY_PRESSURE"
    SELL_PRESSURE = "SELL_PRESSURE"
    BALANCED = "BALANCED"
    LIQUIDITY_UNSTABLE = "LIQUIDITY_UNSTABLE"
    DATA_UNAVAILABLE = "DATA_UNAVAILABLE"


class MicrostructureAssessment(Contract):
    symbol: Symbol
    as_of: UtcDatetime
    state: MicrostructureState
    book_synchronised: bool
    quality_score: Score | None = None
    spread_bps: float | None = Field(default=None, ge=0)
    bid_depth_usdt: dict[int, NonNegativeDecimal] = Field(default_factory=dict)  # levels -> USDT
    ask_depth_usdt: dict[int, NonNegativeDecimal] = Field(default_factory=dict)
    imbalance: SignedUnit | None = None  # (bid - ask) / (bid + ask)
    cvd: FinDecimal | None = None
    buy_sell_ratio: float | None = Field(default=None, ge=0)
    est_slippage_bps: float | None = Field(default=None, ge=0)
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        unreliable = {MicrostructureState.DATA_UNAVAILABLE, MicrostructureState.LIQUIDITY_UNSTABLE}
        if not self.book_synchronised and self.state not in unreliable:
            raise ValueError("an unsynchronised book cannot produce a pressure/balanced state")
        if self.state is MicrostructureState.DATA_UNAVAILABLE and self.quality_score is not None:
            raise ValueError("DATA_UNAVAILABLE must not carry a quality score")
        return self


class BTCStance(StrEnum):
    SUPPORTIVE = "SUPPORTIVE"
    NEUTRAL = "NEUTRAL"
    OPPOSING = "OPPOSING"
    HIGH_RISK = "HIGH_RISK"
    UNAVAILABLE = "UNAVAILABLE"


class BTCInfluenceAssessment(Contract):
    as_of: UtcDatetime
    target_symbol: Symbol
    direction_evaluated: Direction
    stance: BTCStance
    score: Score | None  # None when UNAVAILABLE
    requires_additional_confirmation: bool
    btc_shock_detected: bool
    correlation: SignedUnit | None = None
    correlation_sample_size: int = Field(default=0, ge=0)
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        adverse = self.stance in (BTCStance.OPPOSING, BTCStance.HIGH_RISK)
        if (adverse or self.btc_shock_detected) and not self.requires_additional_confirmation:
            raise ValueError("BTC opposition/shock must require additional confirmation")
        if (self.stance is BTCStance.UNAVAILABLE) != (self.score is None):
            raise ValueError("score must be None iff stance is UNAVAILABLE")
        if self.correlation is not None and self.correlation_sample_size < 2:
            raise ValueError("correlation requires its sample size")
        return self
