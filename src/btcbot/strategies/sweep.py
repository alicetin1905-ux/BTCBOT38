"""Strategy C: reversal after a sweep of equal highs or lows."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from btcbot.contracts.analysis import LiquidityKind, StructureEventType
from btcbot.contracts.analysis import RegimeLabel as L
from btcbot.contracts.common import Direction
from btcbot.strategies.base import Module, Permitted, Setup, Strategy, bias_of, sign, value
from btcbot.strategies.context import StrategyContext


class SweepReversal(Strategy):
    id = "sweep"
    title = "Liquidity sweep reversal"
    hypothesis = (
        "When price trades through equal highs or lows and closes back, and then moves away with "
        "displacement and a break of structure, the move against the sweep continues."
    )
    uses = frozenset({Module.MICROSTRUCTURE, Module.BTC_INFLUENCE, Module.SMC})
    core = frozenset({Module.SMC})
    permitted = Permitted(
        long=frozenset({L.RANGE, L.BULL_TREND}),
        short=frozenset({L.RANGE, L.BEAR_TREND}),
        blocked=frozenset({L.EVENT_DRIVEN, L.VOLATILITY_EXPANSION}),
        against_trend_if=frozenset({L.TREND_EXHAUSTION}),
    )

    @property
    def version(self) -> str:
        return self.cfg.strategies.sweep.version

    @property
    def settings(self) -> dict[str, Any]:
        return self.cfg.strategies.sweep.model_dump(mode="json")

    def find(self, ctx: StrategyContext, d: Direction) -> Setup | str:
        c, s, k = self.cfg.strategies.sweep, sign(d), LiquidityKind
        long = d is Direction.LONG
        f, m = ctx.frames[self.tf_setup], ctx.frames[self.tf_momentum]
        oldest = ctx.closed_at - timedelta(minutes=c.max_age_minutes)
        sweep = next(
            (
                z
                for z in f.levels(k.LIQUIDITY_SWEEP)
                if z.detected_at >= oldest and z.is_valid and z.directional_context is bias_of(d)
            ),
            None,
        )
        if sweep is None:
            return "no valid liquidity sweep"
        at = sweep.detected_at
        i = f.since(at - f.timeframe.duration)
        closed = float(f.close[i])
        # Equal lows below (highs above) the price that this bar traded through and gave back.
        equal = [
            z
            for z in f.levels(k.EQUAL_LOWS if long else k.EQUAL_HIGHS, k.LIQUIDITY_POOL)
            if z.invalidated_at == at
            and z.directional_context is not bias_of(d)
            and s * (closed - float(z.price_low if long else z.price_high)) > 0
        ]
        if not equal:
            return "the sweep did not take equal highs or lows"
        size = float(f.high[i] - f.low[i])
        back = closed - float(f.low[i]) if long else float(f.high[i]) - closed
        if size <= 0 or back / size < float(c.min_rejection):
            return "the sweep bar shows no rejection"
        moved = [
            z
            for z in m.levels(k.DISPLACEMENT)
            if z.detected_at > at and z.is_valid and z.directional_context is bias_of(d)
        ]
        if not moved:
            return "no displacement away from the sweep"
        broke = [
            x
            for x in m.events(at)
            if x.detected_at > at
            and x.type in (StructureEventType.BOS, StructureEventType.CHOCH)
            and x.direction is bias_of(d)
            and x.invalidated_at is None
        ]
        if not broke:
            return "no structural confirmation after the sweep"
        atr = value(f, "atr")
        level = float(sweep.price_high if long else sweep.price_low)
        extreme = float(sweep.price_low if long else sweep.price_high)
        price = float(ctx.frames[self.tf_entry].close[-1])
        if atr is None or atr <= 0:
            return "ATR undefined (warm-up)"
        if s * (price - level) > float(c.max_extension_atr) * atr:
            return "the reversal entry has been missed"
        weak = self.confirmed(ctx.frames[self.tf_entry], d)
        if weak:
            return weak
        return Setup(
            setup_id=f"sweep {ctx.symbol} {d.value} {at.isoformat()}",
            kind=None,
            level=None,
            level_timeframe=None,
            anchor=extreme,
            frame=f,
            invalidation=f"a trade through the sweep extreme {extreme:g}",
            evidence=(
                f"30M sweep of equal {'lows' if long else 'highs'} at {level:g}, {at.isoformat()}",
                f"rejection: closed back {back / size:.0%} of the bar",
                f"15M displacement at {moved[0].detected_at.isoformat()}",
                f"15M {broke[0].type.value} at {broke[0].detected_at.isoformat()}",
            ),
        )
