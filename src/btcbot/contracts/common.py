"""Shared contract primitives: base model, strict field types and enums."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, Strict

from btcbot.core.time import ensure_utc


class Contract(BaseModel):
    """Base for all data contracts: immutable, no unknown fields."""

    model_config = ConfigDict(frozen=True, extra="forbid", validate_default=True)


def _reject_float(value: Any) -> Any:
    # Floats carry binary rounding error; financial values must arrive as
    # Decimal, int or exact decimal strings (Bybit sends strings).
    if isinstance(value, float):
        raise ValueError("float is not accepted for financial values; use Decimal or str")
    return value


#: Timezone-aware datetime normalised to UTC. Naive datetimes and epoch ints
#: are rejected so adapters must convert explicitly (core.time.from_epoch_ms).
UtcDatetime = Annotated[datetime, Strict(), AfterValidator(ensure_utc)]

FinDecimal = Annotated[Decimal, BeforeValidator(_reject_float), Field(allow_inf_nan=False)]
PositiveDecimal = Annotated[
    Decimal, BeforeValidator(_reject_float), Field(gt=0, allow_inf_nan=False)
]
NonNegativeDecimal = Annotated[
    Decimal, BeforeValidator(_reject_float), Field(ge=0, allow_inf_nan=False)
]
Score = Annotated[float, Field(ge=0.0, le=100.0, allow_inf_nan=False)]
UnitInterval = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
SignedUnit = Annotated[float, Field(ge=-1.0, le=1.0, allow_inf_nan=False)]
Symbol = Annotated[str, Field(pattern=r"^[A-Z0-9]{1,30}USDT$")]  # one: "4USDT"
NonEmptyStr = Annotated[str, Field(min_length=1)]


class Timeframe(StrEnum):
    """Values equal Bybit v5 ``interval`` identifiers."""

    M5 = "5"
    M15 = "15"
    M30 = "30"
    H1 = "60"
    H4 = "240"
    D1 = "D"

    @property
    def duration(self) -> timedelta:
        if self is Timeframe.D1:
            return timedelta(days=1)
        return timedelta(minutes=int(self.value))


class Direction(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"


class SignalAction(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"
    NO_TRADE = "NO_TRADE"


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class Bias(StrEnum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    NEUTRAL = "NEUTRAL"


def check_bracket(
    direction: Direction | SignalAction,
    entry: Decimal,
    stop_loss: Decimal,
    take_profits: list[Decimal] | tuple[Decimal, ...],
) -> None:
    """Validate price ordering: LONG sl < entry < tp1 < tp2 ...; SHORT inverse."""
    if direction in (Direction.LONG, SignalAction.LONG):
        chain = [stop_loss, entry, *take_profits]
    elif direction in (Direction.SHORT, SignalAction.SHORT):
        chain = [*reversed(take_profits), entry, stop_loss]
    else:
        raise ValueError("price bracket requires LONG or SHORT")
    if any(a >= b for a, b in itertools.pairwise(chain)):
        raise ValueError(
            f"invalid {direction.value} bracket ordering: stop={stop_loss} entry={entry} "
            f"take_profits={list(take_profits)}"
        )
