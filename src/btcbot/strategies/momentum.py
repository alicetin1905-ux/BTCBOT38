"""Strategy D: momentum continuation out of a consolidation, with the trend."""

from __future__ import annotations

from typing import Any

from btcbot.contracts.analysis import RegimeLabel as L
from btcbot.contracts.analysis import SetupKind, StructureZoneKind
from btcbot.contracts.common import Direction
from btcbot.strategies.base import Module, Permitted, Setup, Strategy, bias_of, sign, value
from btcbot.strategies.context import StrategyContext
from btcbot.strategies.trend import averages_aligned


class MomentumContinuation(Strategy):
    id = "momentum"
    title = "Momentum continuation"
    hypothesis = (
        "In an aligned trend, a close out of a 15M consolidation with expanding volume and range "
        "is followed by continuation."
    )
    uses = frozenset({Module.VOLUME, Module.MICROSTRUCTURE, Module.BTC_INFLUENCE})
    permitted = Permitted(
        long=frozenset({L.BULL_TREND}),
        short=frozenset({L.BEAR_TREND}),
        blocked=frozenset({L.EVENT_DRIVEN, L.TREND_EXHAUSTION}),
    )

    @property
    def version(self) -> str:
        return self.cfg.strategies.momentum.version

    @property
    def settings(self) -> dict[str, Any]:
        return self.cfg.strategies.momentum.model_dump(mode="json")

    def find(self, ctx: StrategyContext, d: Direction) -> Setup | str:
        c, s = self.cfg.strategies.momentum, sign(d)
        t, m = ctx.frames[self.tf_trend], ctx.frames[self.tf_momentum]
        if m.closed_at != ctx.closed_at:
            return "only at the close of a 15M bar"
        close = float(m.close[-1])
        boxes = [
            z
            for z in m.zones(StructureZoneKind.CONSOLIDATION)
            if z.invalidated_at == ctx.closed_at
            and s * (close - float(z.price_high if s > 0 else z.price_low)) > 0
        ]
        if not boxes:
            return "no close out of a consolidation"
        box = boxes[0]
        edge, other = box.price_high, box.price_low
        if s < 0:
            edge, other = other, edge
        if t.trend is not bias_of(d) or not averages_aligned(t, d):
            return "1H trend is not aligned"
        rv = value(m, "relative_volume")
        if self.on(Module.VOLUME) and (rv is None or rv < float(c.min_relative_volume)):
            return f"volume {rv or 0:.2f} < {c.min_relative_volume}"
        atr = value(m, "atr", -2)
        body = s * float(m.close[-1] - m.open[-1])
        if atr is None or atr <= 0 or body / atr < float(c.min_body_atr):
            return "no momentum in the bar that left the consolidation"
        width, before = value(m, "bb_bandwidth"), value(m, "bb_bandwidth", -2)
        if width is None or before is None or width <= before:
            return "volatility does not expand"
        if s * (close - float(edge)) > float(c.max_extension_atr) * atr:
            return "price is already too far from the consolidation"
        weak = self.confirmed(ctx.frames[self.tf_entry], d)
        if weak:
            return weak
        return Setup(
            setup_id=f"momentum {ctx.symbol} {d.value} {box.detected_at.isoformat()}",
            kind=SetupKind.BREAKOUT,
            level=edge,
            level_timeframe=m.timeframe,
            anchor=float(other),
            frame=m,
            invalidation=f"a trade through {other:g}, the other side of the consolidation",
            evidence=(
                f"15M close out of the consolidation {box.price_low:g}-{box.price_high:g}",
                f"body {body / atr:.2f} ATR"
                + (f", relative volume {rv:.2f}" if rv is not None else ""),
                f"Bollinger bandwidth {before:.4f} -> {width:.4f}",
                "1H structure and averages aligned",
            ),
        )
