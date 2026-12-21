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
    BOS = "BOS"  # break of structure in the trend direction (continuation)
    CHOCH = "CHOCH"  # break against the trend: change of character
    EXHAUSTION = "EXHAUSTION"  # momentum divergence at a new extreme


class StructureEvent(Contract):
    type: StructureEventType
    direction: Bias
    level: PositiveDecimal  # the swing level that was broken (or the new extreme)
    swing_pivot_time: UtcDatetime  # pivot bar of that swing
    detected_at: UtcDatetime  # close of the bar that confirmed the event
    rule_id: NonEmptyStr
    invalidation_rule: NonEmptyStr
    invalidation_price: PositiveDecimal | None = None
    invalidated_at: UtcDatetime | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.detected_at <= self.swing_pivot_time:
            raise ValueError("an event cannot be detected before or at its swing pivot")
        if self.invalidated_at is not None and self.invalidated_at < self.detected_at:
            raise ValueError("cannot be invalidated before detection")
        return self

    def as_of(self, t: datetime) -> Self | None:
        """The event as known at ``t`` (None if not yet detected)."""
        if self.detected_at > t:
            return None
        if self.invalidated_at is not None and self.invalidated_at > t:
            return self.model_copy(update={"invalidated_at": None})
        return self


class MarketStructure(Contract):
    symbol: Symbol
    timeframe: Timeframe
    as_of: UtcDatetime
    swings: tuple[SwingPoint, ...]
    events: tuple[StructureEvent, ...] = ()
    trend_bias: Bias
    # Nearest edges of the valid support (zone top) and resistance (zone bottom) zones.
    support_levels: tuple[PositiveDecimal, ...] = ()
    resistance_levels: tuple[PositiveDecimal, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        known: list[datetime] = [s.confirmed_at for s in self.swings]
        known += [e.detected_at for e in self.events]
        known += [e.invalidated_at for e in self.events if e.invalidated_at is not None]
        if any(t > self.as_of for t in known):
            raise ValueError("lookahead: structure contains items confirmed after as_of")
        return self


class ConfirmationStatus(StrEnum):
    UNCONFIRMED = "UNCONFIRMED"
    CONFIRMED = "CONFIRMED"
    INVALIDATED = "INVALIDATED"


class _Zone(Contract):
    """A price level or zone with its full lifecycle (spec §7).

    Event-sourced: ``detected_at`` is the close of the bar that confirmed it,
    ``invalidated_at`` the close of the bar that invalidated it. ``as_of(t)``
    returns the state an observer had at ``t``.
    """

    symbol: Symbol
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

    def valid_at(self, t: datetime) -> bool:
        return self.detected_at <= t and (self.invalidated_at is None or self.invalidated_at > t)

    def as_of(self, t: datetime) -> Self | None:
        """The zone as known at ``t`` (None if not yet detected)."""
        if self.detected_at > t:
            return None
        if self.invalidated_at is not None and self.invalidated_at > t:
            return self.model_copy(
                update={"status": ConfirmationStatus.CONFIRMED, "invalidated_at": None}
            )
        return self

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.price_low > self.price_high:
            raise ValueError("price_low > price_high")
        if (self.invalidated_at is not None) != (self.status is ConfirmationStatus.INVALIDATED):
            raise ValueError("invalidated_at must be set iff status is INVALIDATED")
        if self.invalidated_at is not None and self.invalidated_at < self.detected_at:
            raise ValueError("cannot be invalidated before detection")
        return self


class StructureZoneKind(StrEnum):
    SUPPORT = "SUPPORT"
    RESISTANCE = "RESISTANCE"
    CONSOLIDATION = "CONSOLIDATION"
    BREAKOUT = "BREAKOUT"
    BREAKDOWN = "BREAKDOWN"
    PREVIOUS_DAY_HIGH = "PREVIOUS_DAY_HIGH"
    PREVIOUS_DAY_LOW = "PREVIOUS_DAY_LOW"


class StructureZone(_Zone):
    kind: StructureZoneKind
    touches: int = Field(default=1, ge=1)  # swing points forming the zone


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
    DISPLACEMENT = "DISPLACEMENT"


class LiquidityLevel(_Zone):
    """Smart-money-concept zone. ``directional_context`` is the side the zone
    favours (e.g. a bullish FVG / order block, or buy-side liquidity above)."""

    kind: LiquidityKind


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
    # Strong opposition, or a shock against the direction: reject unless a later stage
    # has explicit, validated grounds. Context only: this contract can never approve,
    # size or lever a trade (the Risk Engine is independent).
    reject_recommended: bool = False
    features: dict[str, float] = Field(default_factory=dict)  # numeric evidence
    unavailable_inputs: tuple[NonEmptyStr, ...] = ()  # inputs that were missing, never guessed
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        adverse = self.stance in (BTCStance.OPPOSING, BTCStance.HIGH_RISK)
        if (adverse or self.btc_shock_detected) and not self.requires_additional_confirmation:
            raise ValueError("BTC opposition/shock must require additional confirmation")
        if self.stance is BTCStance.UNAVAILABLE and not self.requires_additional_confirmation:
            raise ValueError("missing BTC context must require additional confirmation")
        if self.reject_recommended and not adverse:
            raise ValueError("rejection can only be recommended for OPPOSING or HIGH_RISK")
        if any(v != v or v in (float("inf"), float("-inf")) for v in self.features.values()):
            raise ValueError("features must be finite (omit undefined values)")
        if (self.stance is BTCStance.UNAVAILABLE) != (self.score is None):
            raise ValueError("score must be None iff stance is UNAVAILABLE")
        if self.correlation is not None and self.correlation_sample_size < 2:
            raise ValueError("correlation requires its sample size")
        return self
