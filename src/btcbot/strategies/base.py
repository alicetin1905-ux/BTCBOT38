"""The common strategy interface (spec §40) and the rules all strategies share.

A strategy only describes its own setup in :meth:`Strategy.find`. Everything else is
the same for all of them: required data, permitted regimes, BTC influence, event risk,
order flow, 5M confirmation, stop, targets, costs and room. The answer is a
``StrategySignal``: LONG, SHORT or NO_TRADE, always with the reasons. A signal is a
research result. It cannot size, approve or open anything.
"""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any, ClassVar

import numpy as np

from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import (
    BTCStance,
    ConfirmationVerdict,
    LiquidityKind,
    MarketRegime,
    MicrostructureState,
    RegimeLabel,
    SetupKind,
    StructureZoneKind,
)
from btcbot.contracts.common import Bias, Direction, Side, SignalAction, Timeframe
from btcbot.contracts.trading import SignalRisk, StrategySignal
from btcbot.quant.series import Bars, FloatArray
from btcbot.quant.zones import dec
from btcbot.strategies.context import Frame, StrategyContext


class Module(StrEnum):
    """Parts that can be switched off to study history or to measure their value (§15)."""

    VOLUME = "VOLUME"
    MICROSTRUCTURE = "MICROSTRUCTURE"
    BTC_INFLUENCE = "BTC_INFLUENCE"
    PULLBACK = "PULLBACK"
    SMC = "SMC"
    AI_COMMITTEE = "AI_COMMITTEE"  # judges signals later; never part of a strategy
    EVENT_RISK = "EVENT_RISK"  # not an ablation of §15; only for history without events


@dataclass(frozen=True, slots=True)
class Permitted:
    """The regimes in which a strategy may operate (§12)."""

    long: frozenset[RegimeLabel]
    short: frozenset[RegimeLabel]
    blocked: frozenset[RegimeLabel]  # as a secondary label, for both directions
    #: Secondary labels that allow a trade against the primary trend.
    against_trend_if: frozenset[RegimeLabel] = frozenset()

    def refusal(self, regime: MarketRegime, d: Direction) -> str | None:
        labels = (regime.primary, *regime.secondary)
        stop = [x.value for x in labels if x in self.blocked]
        if stop:
            return f"not permitted in {', '.join(stop)}"
        if regime.primary in (self.long if d is Direction.LONG else self.short):
            return None
        if self.against_trend_if & set(regime.secondary):
            return None
        return f"not permitted in {regime.primary.value}"


@dataclass(frozen=True, slots=True)
class Setup:
    setup_id: str
    kind: SetupKind | None  # breakout strategies are scored as such by the order-flow check
    level: Decimal | None  # the broken level, for that check
    level_timeframe: Timeframe | None
    anchor: float  # the structural invalidation price, before the ATR buffer
    frame: Frame  # its ATR scales the stop
    invalidation: str
    evidence: tuple[str, ...]


def sign(d: Direction) -> float:
    return 1.0 if d is Direction.LONG else -1.0


def bias_of(d: Direction) -> Bias:
    return Bias.BULLISH if d is Direction.LONG else Bias.BEARISH


def favourable(f: Frame, d: Direction) -> Any:
    """Highs for LONG, lows for SHORT: prices in the trade direction."""
    return f.high if d is Direction.LONG else f.low


def adverse(f: Frame, d: Direction) -> Any:
    return f.low if d is Direction.LONG else f.high


def worst(d: Direction, prices: Iterable[float]) -> float:
    return min(prices) if d is Direction.LONG else max(prices)


def value(f: Frame, name: str, k: int = -1) -> float | None:
    """An indicator value, or None while it is undefined."""
    x = f.ind(name)
    if not -len(x) <= k < len(x):
        return None
    v = float(x[k])
    return v if np.isfinite(v) else None


class Strategy(ABC):
    id: ClassVar[str]
    title: ClassVar[str]
    hypothesis: ClassVar[str]
    uses: ClassVar[frozenset[Module]]
    core: ClassVar[frozenset[Module]] = frozenset()  # without these there is no strategy left
    permitted: ClassVar[Permitted]
    #: True: no targets. The stop follows ``exit_line`` until it is hit (RESEARCH_LOG.md).
    trails: ClassVar[bool] = False
    exact_stop: ClassVar[bool] = False  # its stop is not moved by ``stop_buffer_atr``
    needs_room: ClassVar[bool] = True  # refuse without room to the next opposing level

    def __init__(self, cfg: AppConfig, without: Iterable[Module] = ()) -> None:
        self.cfg = cfg
        self.common = cfg.strategies.common
        self.without = frozenset(without)
        c = cfg.timeframes
        self.tf_regime, self.tf_trend, self.tf_setup = c.regime, c.trend, c.setup
        self.tf_momentum, self.tf_entry = c.momentum, c.entry
        if self.without & self.core:
            raise ValueError(f"{self.id} cannot work without {sorted(self.without & self.core)}")

    # ------------------------------------------------------------- identity
    @property
    @abstractmethod
    def version(self) -> str: ...

    @property
    @abstractmethod
    def settings(self) -> dict[str, Any]:
        """The strategy's own settings."""

    def parameters(self) -> dict[str, Any]:
        """Everything in the configuration that can change a signal."""

        def labels(x: frozenset[RegimeLabel]) -> list[str]:
            return sorted(v.value for v in x)

        c, p = self.cfg, self.permitted
        shared = ["timeframes", "pullback", "take_profit", "costs", "quant", "regime"]
        shared += ["btc_influence", "microstructure", "events"]
        return {
            "own": self.settings,
            "common": self.common.model_dump(mode="json"),
            "regimes": {
                "long": labels(p.long),
                "short": labels(p.short),
                "blocked": labels(p.blocked),
                "against_trend_if": labels(p.against_trend_if),
            },
            **{name: getattr(c, name).model_dump(mode="json") for name in shared},
        }

    def parameter_hash(self) -> str:
        text = json.dumps(self.parameters(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(f"{self.id} {self.version} {text}".encode()).hexdigest()

    # ------------------------------------------------------------ evaluation
    @abstractmethod
    def find(self, ctx: StrategyContext, d: Direction) -> Setup | str:
        """The setup in this direction, or why there is none."""

    @property
    def max_stop_atr(self) -> float:
        """A wider stop is refused. In ATR of the frame of the setup."""
        return float(self.common.max_stop_atr)

    def exit_line(self, bars: Bars) -> FloatArray:
        """For a strategy that trails: per bar of the regime timeframe the stop after its close.
        Positive = for a LONG, negative = for a SHORT, NaN = none. Only earlier bars count."""
        raise NotImplementedError(f"{self.id} has targets, not a line")

    def on(self, m: Module) -> bool:
        return m not in self.without

    def evaluate(self, ctx: StrategyContext) -> StrategySignal:
        blocked = self._cannot_judge(ctx)
        if blocked:
            return self._no_trade(ctx, blocked)
        found, why = [], []
        for d in Direction:
            r = self._direction(ctx, d)
            if isinstance(r, str):
                why.append(f"{d.value}: {r}")
            else:
                found.append(r)
        if len(found) == 1:
            return found[0]
        if found:
            why = ["setups in both directions at once: no clear direction"]
        return self._no_trade(ctx, why)

    def _no_trade(self, ctx: StrategyContext, why: list[str]) -> StrategySignal:
        return StrategySignal(
            strategy_id=self.id,
            strategy_version=self.version,
            symbol=ctx.symbol,
            as_of=ctx.as_of,
            snapshot_id=ctx.snapshot_id,
            action=SignalAction.NO_TRADE,
            regime=ctx.regime.primary if ctx.regime else None,
            without=tuple(sorted(self.without)),
            evidence=tuple(why),
        )

    def _cannot_judge(self, ctx: StrategyContext) -> list[str]:
        why = [f"data: {m}" for m in ctx.missing]
        if not why and ctx.regime is None:
            why = [f"no regime: {r}" for r in ctx.regime_reasons]
        if self.on(Module.EVENT_RISK):
            if ctx.events is None:
                why.append("event risk not assessed")
            elif not ctx.events.entries_allowed:
                why.append(f"event risk: {ctx.events.restriction.value}")
        return why

    def _direction(self, ctx: StrategyContext, d: Direction) -> StrategySignal | str:
        assert ctx.regime is not None
        refused = self.permitted.refusal(ctx.regime, d)
        if refused:
            return refused
        setup = self.find(ctx, d)
        if isinstance(setup, str):
            return setup
        evidence = [*setup.evidence]
        for check in (self._btc, self._order_flow):
            ok, note = check(ctx, d, setup)
            if not ok:
                return note
            if note:
                evidence.append(note)
        return self._signal(ctx, d, setup, evidence)

    # ---------------------------------------------------------- shared checks
    def confirmed(self, f: Frame, d: Direction, strict: bool = False) -> str | None:
        """Valid 5M confirmation (§9), or why not: the last bar closed in the trade
        direction, with a real body, beyond the previous bar."""
        if len(f) < 2:
            return "no 5M confirmation: no previous bar"
        s = sign(d)
        o, h, lo, c = (float(x[-1]) for x in (f.open, f.high, f.low, f.close))
        if h <= lo or s * (c - o) / (h - lo) < float(self.common.confirm_min_body):
            return "no 5M confirmation: no convincing close in the trade direction"
        if s * (c - float(favourable(f, d)[-2])) <= 0:
            return "no 5M confirmation: not beyond the previous bar"
        if strict:
            rv, need = value(f, "relative_volume"), float(self.common.strict_relative_volume)
            if rv is None or rv < need:
                return f"BTC asks for additional confirmation: 5M volume {rv or 0:.2f} < {need}"
        return None

    def _btc(self, ctx: StrategyContext, d: Direction, _: Setup) -> tuple[bool, str]:
        if not self.on(Module.BTC_INFLUENCE):
            return True, ""
        b = ctx.btc(d)
        if b is None or b.stance is BTCStance.UNAVAILABLE:
            return False, "BTC influence unavailable"
        if b.reject_recommended:
            return False, f"BTC opposes: {b.stance.value}, score {b.score}"
        if b.requires_additional_confirmation:
            weak = self.confirmed(ctx.frames[self.tf_entry], d, strict=True)
            if weak:
                return False, weak
        return True, f"BTC influence {b.stance.value}, score {b.score}"

    def _order_flow(self, ctx: StrategyContext, d: Direction, s: Setup) -> tuple[bool, str]:
        if not self.on(Module.MICROSTRUCTURE):
            return True, ""
        m = ctx.microstructure
        if m is None or m.state is MicrostructureState.DATA_UNAVAILABLE:
            return False, "no live order book and trade flow"
        if m.reject_recommended:
            return False, f"microstructure rejects: {m.reasons[0]}"
        if s.kind is not None and s.level is not None and s.level_timeframe is not None:
            c = ctx.confirmation(s.kind, d, s.level, s.level_timeframe)
            if c is None or c.verdict is not ConfirmationVerdict.CONFIRMED:
                return False, "order flow: " + "; ".join(c.reasons if c else ["unavailable"])
            return True, f"order flow confirms the {s.kind.value.lower()}, score {c.score:.0f}"
        pressure = m.features.get("pressure", 0.0)
        if m.cvd is None:
            return False, "order flow: CVD window not complete"
        if sign(d) * pressure <= 0:
            return False, f"order flow does not lean {d.value} (pressure {pressure:+.2f})"
        side = Side.BUY if d is Direction.LONG else Side.SELL
        if not any(q.side is side and q.adequate for q in m.execution):
            return False, "execution quality is not adequate"
        return True, f"order flow leans {d.value} (pressure {pressure:+.2f})"

    # ----------------------------------------------------------- price levels
    def _signal(
        self, ctx: StrategyContext, d: Direction, s: Setup, evidence: list[str]
    ) -> StrategySignal | str:
        """Entry at the last close, structural stop, targets in R. Or why it is refused."""
        c, sg = self.common, sign(d)
        atr = value(s.frame, "atr")
        if atr is None or atr <= 0:
            return "ATR undefined (warm-up)"
        entry = ctx.frames[self.tf_entry].last_close
        anchor, note = self._behind_order_block(s, d)
        stop = dec(anchor - sg * float(c.stop_buffer_atr) * atr)
        r = (entry - stop) * int(sg)
        if stop <= 0 or r <= 0:
            return "price is already beyond the invalidation"
        in_atr = float(r) / atr
        if not float(c.min_stop_atr) <= in_atr <= self.max_stop_atr:
            return f"stop at {in_atr:.2f} ATR, outside {c.min_stop_atr}-{self.max_stop_atr:g}"
        multiples = () if self.trails else self.cfg.take_profit.r_multiples
        targets = tuple(entry + int(sg) * r * m for m in multiples)
        if targets and targets[-1] <= 0:
            return "target below zero"
        cost = self._round_trip_bps(ctx, d)
        cost_r = cost / 1e4 * float(entry / r)
        if cost_r > float(c.max_cost_r):
            return f"costs of {cost_r:.2f} R exceed {c.max_cost_r} R"
        room = self._room(ctx, d, float(entry), float(r))
        if self.needs_room and room is not None and room < float(c.min_room_r):
            return f"only {room:.2f} R of room to the next opposing level"
        assert ctx.regime is not None
        return StrategySignal(
            strategy_id=self.id,
            strategy_version=self.version,
            symbol=ctx.symbol,
            as_of=ctx.as_of,
            snapshot_id=ctx.snapshot_id,
            action=SignalAction(d.value),
            regime=ctx.regime.primary,
            setup_id=s.setup_id,
            entry_price=entry,
            stop_loss=stop,
            take_profits=targets,
            invalidation=s.invalidation,
            risk=SignalRisk(
                stop_distance=r,
                stop_distance_pct=float(r / entry) * 100,
                stop_distance_atr=in_atr,
                round_trip_cost_bps=cost,
                round_trip_cost_r=cost_r,
                reward_to_risk=tuple(float(m) for m in multiples),
                room_r=room,
            ),
            without=tuple(sorted(self.without)),
            evidence=(*evidence, *([note] if note else [])),
        )

    def _behind_order_block(self, s: Setup, d: Direction) -> tuple[float, str]:
        """A valid order block around the invalidation price moves the stop behind it."""
        if not self.on(Module.SMC) or Module.SMC not in self.uses:
            return s.anchor, ""
        blocks = [
            z
            for z in s.frame.levels(LiquidityKind.ORDER_BLOCK)
            if z.is_valid
            and z.directional_context is bias_of(d)
            and float(z.price_low) <= s.anchor <= float(z.price_high)
        ]
        if not blocks:
            return s.anchor, ""
        edge = worst(
            d, [float(z.price_low if d is Direction.LONG else z.price_high) for z in blocks]
        )
        return edge, f"stop behind the order block at {edge:g}"

    def _round_trip_bps(self, ctx: StrategyContext, d: Direction) -> float:
        """Taker fees and slippage, in and out. A worse measured cost replaces the assumption."""
        costs = self.cfg.costs
        slip = float(costs.base_slippage_bps)
        if self.on(Module.MICROSTRUCTURE) and ctx.microstructure is not None:
            measured = [q.total_cost_bps for q in ctx.microstructure.execution]
            slip = max([slip, *(x for x in measured if x is not None)])
        return 2 * (float(costs.taker_fee_pct) * 100 + slip)

    def _room(self, ctx: StrategyContext, d: Direction, entry: float, r: float) -> float | None:
        """Distance in R to the nearest valid opposing level beyond the entry."""
        k = StructureZoneKind
        kinds = (
            (k.RESISTANCE, k.PREVIOUS_DAY_HIGH)
            if d is Direction.LONG
            else (k.SUPPORT, k.PREVIOUS_DAY_LOW)
        )
        edges = [
            float(z.price_low if d is Direction.LONG else z.price_high)
            for tf in (self.tf_trend, self.tf_setup)
            for z in ctx.frames[tf].zones(*kinds)
            if z.is_valid
        ]
        ahead = [sign(d) * (e - entry) / r for e in edges if sign(d) * (e - entry) > 0]
        return min(ahead) if ahead else None
