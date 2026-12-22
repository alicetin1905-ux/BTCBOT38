"""Mutable builder for event-sourced zones, shared by structure and SMC.

A zone is created at the close of bar ``detected`` and is checked against
later bars only. When its test fires at bar ``i`` it is invalidated at the
close of bar ``i``. Bounds never change after detection, so the zone as
known at any time is exactly reproducible from a truncated history.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

import numpy as np

from btcbot.contracts.analysis import (
    ConfirmationStatus,
    LiquidityKind,
    LiquidityLevel,
    StructureZone,
    StructureZoneKind,
)
from btcbot.contracts.common import Bias
from btcbot.quant.series import Bars

GAP_CLAUSE = "; or a data gap (nothing is carried across missing candles)"

#: Test run on each later bar: returns True when the zone is invalidated.
Breaks = Callable[[int], bool]


def dec(x: float) -> Decimal:
    """Float tolerance to an exact Decimal (8 dp is far below any tick size)."""
    return Decimal(repr(float(x))).quantize(Decimal("1e-8"))


def finite(x: float) -> bool:
    return bool(np.isfinite(x))


@dataclass(slots=True)
class LiveZone:
    kind: StructureZoneKind | LiquidityKind
    lo: Decimal
    hi: Decimal
    detected: int  # bar index of detection
    context: Bias
    rule_id: str
    invalidation_rule: str
    invalidation_price: Decimal | None
    breaks: Breaks
    touches: int = 1
    invalidated: int | None = None

    def check(self, i: int) -> bool:
        """Run the invalidation test for bar ``i``; record it. True if it fired now."""
        if self.invalidated is None and i > self.detected and self.breaks(i):
            self.invalidated = i
            return True
        return False

    def expire(self, i: int) -> None:
        if self.invalidated is None:
            self.invalidated = i

    def _common(self, bars: Bars) -> dict[str, object]:
        inv_price = self.invalidation_price
        return {
            "symbol": bars.symbol,
            "timeframe": bars.timeframe,
            "price_low": self.lo,
            "price_high": self.hi,
            "detected_at": bars.close_time(self.detected),
            "directional_context": self.context,
            "status": (
                ConfirmationStatus.CONFIRMED
                if self.invalidated is None
                else ConfirmationStatus.INVALIDATED
            ),
            "rule_id": self.rule_id,
            "invalidation_rule": self.invalidation_rule + GAP_CLAUSE,
            "invalidation_price": inv_price if inv_price is not None and inv_price > 0 else None,
            "invalidated_at": (
                None if self.invalidated is None else bars.close_time(self.invalidated)
            ),
        }

    def structure_zone(self, bars: Bars) -> StructureZone:
        assert isinstance(self.kind, StructureZoneKind)
        return StructureZone(kind=self.kind, touches=self.touches, **self._common(bars))

    def liquidity_level(self, bars: Bars) -> LiquidityLevel:
        assert isinstance(self.kind, LiquidityKind)
        return LiquidityLevel(kind=self.kind, **self._common(bars))
