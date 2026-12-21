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
    Side,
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


def _finite(features: dict[str, float]) -> None:
    if any(v != v or v in (float("inf"), float("-inf")) for v in features.values()):
        raise ValueError("features must be finite (omit undefined values)")


class WallStatus(StrEnum):
    NEW = "NEW"
    PERSISTENT = "PERSISTENT"


class LiquidityWall(Contract):
    """A visible concentration of resting size. Visible is not the same as genuine."""

    side: Side  # BUY = bid wall
    price: PositiveDecimal
    notional_usdt: PositiveDecimal
    multiple_of_median: float = Field(gt=0)
    distance_bps: float = Field(ge=0)  # from the mid price
    age_seconds: float = Field(ge=0)
    status: WallStatus


class ExecutionQuality(Contract):
    """Estimated taker cost of one market order against the visible book.

    An estimate from resting orders at one moment: no latency, no hidden or RPI
    liquidity, no reaction of other participants, no fees.
    """

    symbol: Symbol
    as_of: UtcDatetime
    side: Side
    notional_usdt: PositiveDecimal
    complete: bool  # the visible book could fill the whole size
    levels_used: int = Field(ge=0)
    average_price: PositiveDecimal | None = None
    spread_cost_bps: float = Field(ge=0)  # half the spread: mid -> best price
    slippage_bps: float | None = Field(default=None, ge=0)  # best -> average fill price
    impact_bps: float | None = Field(default=None, ge=0)  # best -> worst price reached
    total_cost_bps: float | None = Field(default=None, ge=0)  # mid -> average fill price
    depth_share: float | None = Field(default=None, ge=0)  # size / depth within allowed slippage
    adequate: bool
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        costs = (self.average_price, self.slippage_bps, self.impact_bps, self.total_cost_bps)
        if self.complete != all(c is not None for c in costs):
            raise ValueError("cost figures are given if and only if the size can be filled")
        if self.adequate and not self.complete:
            raise ValueError("an incomplete fill is never adequate")
        return self


class MicrostructureAssessment(Contract):
    symbol: Symbol
    as_of: UtcDatetime
    state: MicrostructureState
    book_synchronised: bool
    quality_score: Score | None = None  # market conditions only; direction-neutral
    mid_price: PositiveDecimal | None = None
    spread_bps: float | None = Field(default=None, ge=0)
    bid_depth_usdt: dict[int, NonNegativeDecimal] = Field(default_factory=dict)  # levels -> USDT
    ask_depth_usdt: dict[int, NonNegativeDecimal] = Field(default_factory=dict)
    imbalance: SignedUnit | None = None  # (bid - ask) / (bid + ask)
    cvd: FinDecimal | None = None  # USDT, over the long flow window
    buy_sell_ratio: float | None = Field(default=None, ge=0)
    est_slippage_bps: float | None = Field(default=None, ge=0)  # worst side, at `notional_usdt`
    notional_usdt: PositiveDecimal | None = None  # size the execution estimates are for
    execution: tuple[ExecutionQuality, ...] = ()  # BUY and SELL
    walls: tuple[LiquidityWall, ...] = ()
    # Measured evidence against trading now (unstable liquidity, inadequate execution).
    # False never means approval: the state may still be DATA_UNAVAILABLE.
    reject_recommended: bool = False
    features: dict[str, float] = Field(default_factory=dict)
    unavailable_inputs: tuple[NonEmptyStr, ...] = ()
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        unreliable = {MicrostructureState.DATA_UNAVAILABLE, MicrostructureState.LIQUIDITY_UNSTABLE}
        if not self.book_synchronised and self.state not in unreliable:
            raise ValueError("an unsynchronised book cannot produce a pressure/balanced state")
        if self.state is MicrostructureState.DATA_UNAVAILABLE and self.quality_score is not None:
            raise ValueError("DATA_UNAVAILABLE must not carry a quality score")
        if self.state is MicrostructureState.LIQUIDITY_UNSTABLE and not self.reject_recommended:
            raise ValueError("unstable liquidity must recommend rejection")
        if not self.book_synchronised and (self.spread_bps is not None or self.execution):
            raise ValueError("an unsynchronised book must not yield book metrics")
        _finite(self.features)
        return self


class SetupKind(StrEnum):
    BREAKOUT = "BREAKOUT"  # judged at the breakout itself
    PULLBACK = "PULLBACK"  # judged on the retracement after a breakout


class ConfirmationVerdict(StrEnum):
    CONFIRMED = "CONFIRMED"
    NOT_CONFIRMED = "NOT_CONFIRMED"
    REJECTED = "REJECTED"  # unstable liquidity or inadequate execution
    UNAVAILABLE = "UNAVAILABLE"  # a required input is missing


class EntryConfirmation(Contract):
    """Microstructure evidence for one breakout or pullback (spec 13.5).

    CONFIRMED is supporting evidence only. It cannot approve, size or lever a trade.
    """

    symbol: Symbol
    as_of: UtcDatetime
    setup: SetupKind
    direction: Direction
    breakout_level: PositiveDecimal
    verdict: ConfirmationVerdict
    score: Score | None  # None iff UNAVAILABLE
    components: dict[str, float] = Field(default_factory=dict)  # each in [0, 1]
    microstructure_state: MicrostructureState
    unavailable_inputs: tuple[NonEmptyStr, ...] = ()
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        unavailable = self.verdict is ConfirmationVerdict.UNAVAILABLE
        if unavailable != (self.score is None):
            raise ValueError("score must be None iff the verdict is UNAVAILABLE")
        if unavailable and not self.unavailable_inputs:
            raise ValueError("UNAVAILABLE must name the missing inputs")
        unreliable = {MicrostructureState.DATA_UNAVAILABLE, MicrostructureState.LIQUIDITY_UNSTABLE}
        if (
            self.verdict is ConfirmationVerdict.CONFIRMED
            and self.microstructure_state in unreliable
        ):
            raise ValueError("unavailable or unstable microstructure can never confirm")
        if any(not 0 <= v <= 1 for v in self.components.values()):
            raise ValueError("components must lie in [0, 1]")
        return self


class LiveStress(Contract):
    """Live order-book and liquidation stress of one market (BTC shock inputs, §14).

    ``None`` means the input was unavailable, which is not the same as calm.
    """

    symbol: Symbol
    as_of: UtcDatetime
    liquidity_deteriorating: bool | None = None
    liquidation_spike: bool | None = None
    long_liquidations_usdt: NonNegativeDecimal | None = None
    short_liquidations_usdt: NonNegativeDecimal | None = None
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1)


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
        _finite(self.features)
        if (self.stance is BTCStance.UNAVAILABLE) != (self.score is None):
            raise ValueError("score must be None iff stance is UNAVAILABLE")
        if self.correlation is not None and self.correlation_sample_size < 2:
            raise ValueError("correlation requires its sample size")
        return self
